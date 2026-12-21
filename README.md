# Coeos Brain — second brain d'un user pro

Un second brain self-hosted par `docker compose` : la forge de la personne
(Forgejo), sa mémoire sémantique (LightRAG + interface web embarquée) et son
embedder local (bge-m3). Un compose = un user.

## Démarrage

Prérequis : une machine Linux avec Docker Engine + plugin compose et git. Les
fournisseurs de modèles se règlent ensuite dans la page d'administration.

```bash
git clone https://github.com/Odyssai-eu/coeos-brain.git
cd coeos-brain
cp .env.example .env        # renseigner BRAIN_HOST, BRAIN_USER et VAULT_DIR
./scripts/setup.sh          # démarre la box, crée forge, dépôt et vault (rejouable)
```

`setup.sh` fait tout ce que compose ne fait pas : il crée le dossier du vault
**avant** le premier démarrage (sinon Docker le crée au nom de root), démarre
les services s'ils ne tournent pas, crée le compte Forgejo et le dépôt, puis le
vault par `scripts/init-vault.sh` : un clone du dépôt de la forge, avec un
premier commit si elle est vide. Sans ce premier commit la gateway ne peut rien
envoyer. Sur une box qui tourne, il ne redémarre rien.

Ensuite : ouvrir `http://<BRAIN_HOST>:8080` (admin de la box — token dans
`.admin-token`), `http://<BRAIN_HOST>:8767` (LightRAG) et
`http://<BRAIN_HOST>:3001` (Forgejo).

L'admin UI permet : scan et connexion WiFi (NetworkManager de l'hôte via
D-Bus), réglage des fournisseurs et des modèles, redémarrage des services,
mises à jour, et liens vers Forgejo et LightRAG.

## Fournisseurs et modèles

Une seule règle : **un rôle = un fournisseur + un modèle**.

- Un **fournisseur** est un nom, une adresse d'API compatible OpenAI et une clé
  (vide pour un serveur local). On en déclare autant qu'on veut.
- Trois **rôles** : l'extraction et la requête de LightRAG, les embeddings
  (avec leur dimension), l'OCR des scans et des images (modèle vide = pas d'OCR).
- Le modèle se choisit dans la liste du fournisseur, triée, ou se colle à la main.

Tout se règle dans l'onglet « Clés & modèles » ; les réglages sont dans
`runtime/settings.json` (hors dépôt, avec les clés). L'admin en dérive
`runtime/lightrag.env`, que le conteneur LightRAG relit à **chaque démarrage** :
enregistrer redémarre LightRAG, refusé tant qu'une indexation est en cours. La
gateway relit le rôle OCR à chaque usage. Changer l'embedding d'un index non
vide demande une confirmation. Au redémarrage, `lightrag/entrypoint.sh` compare
le modèle et la dimension à la marque `/data/.embedder` : s'ils ont changé,
l'index repart de zéro et l'ancien est gardé une fois dans
`/data/index-precedent`. La réindexation des documents déjà déposés n'existe
pas encore.

### Extraction et embeddings

Mesuré sur la box le 2026-11-30, hors de son index (le guide utilisateur en 31
passages, 18 questions ; trois morceaux pour l'extraction, avec l'invite de
LightRAG) :

| | `qwen/qwen3-30b-a3b-instruct-2507` + `baai/bge-m3` (OpenRouter) | `gemini-3.5-flash-lite` + `gemini-embedding-2` (Google) |
|---|---|---|
| Bon passage en 1er / dans les 3 premiers | 10 et 16 sur 18 | 13 et 16 sur 18 |
| Dimension du vecteur | 1024 | 3072 |
| Extraction, par morceau | 18 à 30 s | 2 s |
| Entités / relations sur 3 morceaux | 36 / 32 | 24 / 19 |
| Lignes mal formées | 0 | 0 |

Une box en service tourne sur la colonne Google depuis ce jour, par l'adresse
compatible OpenAI `https://generativelanguage.googleapis.com/v1beta/openai`
(celle qui s'arrête à `/v1` répond 404). LightRAG n'envoie pas la dimension à
un fournisseur « openai » : `EMBEDDING_DIM` doit valoir la dimension native du
modèle, 3072 pour `gemini-embedding-2`. Le même texte seul ou dans un lot de 8
y donne le même vecteur (cosinus 1,0000). Un crédit Google épuisé arrête les
trois rôles d'un coup (HTTP 402).

### OCR

Une règle : **la box garde ce que le modèle a lu en entier, ou échoue avec une
raison lisible** (`gateway/convert.py`). Une page coupée par le modèle
(`finish_reason: length`) est un échec, pas un texte ; une panne passagère (HTTP
408, 429, 5xx, `finish_reason: error`, réseau) est retentée trois fois, page par
page ; un refus du fournisseur remonte son message. Une page blanche d'un PDF est
sautée ; une image ou un PDF sans aucun texte lu échoue.

Mesuré sur la box le 2026-11-30, sur de vrais scans de Wikimedia dont Wikisource
donne la transcription relue (une page par type, un seul passage) :

| Modèle (OpenRouter) | Imprimé dense, 3 colonnes | Manuscrit | Photo de 12 et 21 Mo |
|---|---|---|---|
| `google/gemini-3.5-flash-lite` | 0,990 en 7 s | 0,981 en 3 s | lues en 19 et 17 s |
| `anthropic/claude-haiku-5.5` | 0,991 en 10 s | 0,970 en 10 s | refusées (5 Mo au plus) |
| `qwen/qwen3.8-flash` | 0,988 en 26 s | 0,936 en 27 s | lues en 205 et 159 s |
| `deepseek/deepseek-v4.1-flash` | 0,992 en 18 s | 0,902 en 9 s | non mesuré |
| `z-ai/glm-5.3-flash`, `openai/gpt-5.6-luna` | coupé à 4 000 jetons | 0,93 et 0,90 | non mesuré |

Appelé directement chez Google (`gemini-3.5-flash-lite`), le premier donne la
même qualité plus vite : page imprimée en 4 s, PDF manuscrit de 17 pages en
1 min 35. Le chiffre est la ressemblance avec la transcription (1 = identique). Un manuscrit
lu à 0,98 contient encore des mots faux mais plausibles (« ratures » pour
« larmes ») : rien ne les signale. Coût relevé : moins d'un centime la page.
Non couvert : un PDF qui mêle pages de texte et pages scannées (`parse_pdf`
choisit pour le document entier), les photos HEIC, la réduction d'une image trop
lourde pour le fournisseur.

Les variables `OPENROUTER_API_KEY`, `LLM_MODEL`, `EMBEDDING_*` et `OCR_*` du
`.env` ne servent plus que d'amorce : elles remplissent `runtime/settings.json`
au premier démarrage de l'admin. Ensuite, c'est la page qui fait foi.

## Services

| Service | Image | Port | Rôle |
|---|---|---|---|
| forgejo | `code.forgejo.org/forgejo/forgejo:10` | 3001 http, 2222 git-ssh | forge de l'utilisateur |
| lightrag | build `lightrag/` (lightrag-hku 1.4.16, numpy<2) | 8767 | mémoire sémantique + webui + API |
| embedder | build `embedder/` (fastembed) | 8600 (interne) | option `--profile local-embedder`, hôtes modernes uniquement |
| admin | build `admin/` (FastAPI + UI statique) | **8080** | administration de la box : WiFi, clés, modèles, services, mises à jour |
| postgres | `pgvector/pgvector:pg17` | (interne) | base de la gateway : catalogue et file de travaux |
| gateway | build `gateway/` (FastAPI) | **80** | porte d'entrée `POST /inbox` (fichier, URL, texte) |
| cd | build `cd/` (FastAPI + cdparanoia) | 8090 | module éteint par défaut : lecteur de CD audio en page web, son dans le navigateur ou sur la carte son de la box. Titres et pochette cherchés sur MusicBrainz quand la box a internet (seul le sommaire du disque sort de la box). Adresse courte : `/cd` sur la page de la box, qui renvoie vers ce port. `scripts/module.sh cd on` l'allume, `off` l'éteint ; un module allumé est reconstruit par les mises à jour |
| vertex | build `vertex/` (FastAPI + httpx) | aucun (8092 sur le réseau Docker) | module éteint par défaut : relais vers Google Vertex AI. Il tient le jeton à jour à partir du compte de service déposé dans l'administration (`runtime/vertex.json`) et présente Vertex comme un fournisseur compatible OpenAI, à `http://vertex:8092/v1` : texte et OCR par l'adresse OpenAI de Vertex, embeddings traduits vers l'appel natif. L'allumer : `scripts/module.sh vertex on`, puis déposer le compte dans l'onglet Modèles |

Par défaut, l'embedder est **OpenRouter** (`baai/bge-m3`, dim 1024 — même
espace vectoriel que le bge-m3 local des corpus existants). Le Mac mini 2010
(Core 2 Duo, sous x86-64-v2) ne peut pas servir fastembed/numpy 2 : sur ce
matériel tout le calcul lourd (embeddings + extraction) passe par OpenRouter.

## Règles qui ne se négocient pas

- **L'embedder est l'identité de l'index.** Un index, un modèle, une dimension.
  En changer remet l'index à zéro et exige une ré-ingestion complète : jamais
  sur une box qui a déjà des documents sans l'avoir décidé.
- **Un texte par requête d'embedding** (drift de batch documenté : cosine 0.756
  en lot de 8 sur ce stack). Le shim embedder accepte les listes : ne pas
  lui envoyer de lot.
- **LightRAG épinglé** (`lightrag-hku[api]==1.4.16`). Monter de version = test
  de non-régression sur un corpus jetable, puis épinglage explicite.
- **Jamais de redémarrage LightRAG pendant une extraction** (`pipeline_status
  .busy`) : le store est réécrit sans atomicité. Compose n'attend rien :
  vérifier soi-même que `busy` vaut `false` avant tout arrêt.
- Données = les volumes `forgejo-data`, `lightrag-data`, `embedder-models`, `postgres-data`
  (préfixés du nom du projet compose, ex. `coeos-brain_forgejo-data`).
  **Backup = copie de ces volumes**, rien d'autre.
- Le vault est aussi sur la forge : la gateway y pousse tout ce qu'elle écrit
  (section « Vault et Obsidian »). Un clone du dépôt est donc une copie complète
  du vault, pas des index.

## Alimenter la mémoire

La box écrit seule dans son vault ; personne n'y écrit à la main.

- **Documents** : la page de la box, l'outil `memory_ingest` de Claude et le
  bouton du navigateur les déposent ; la passerelle les convertit en note dans
  `sources/` et les envoie à LightRAG.
- **Journal** : les sessions Claude Code (hooks installés depuis
  `/install/claude-code`) et l'outil `memory_capture` écrivent dans `daily/`.
- **Wiki** : compilé chaque nuit du journal, dans `knowledge/`.
- **Mémoire existante** : `scripts/import-memory.sh <dossier>` reprend un
  `daily/` et un `knowledge/` déjà écrits, sans rien remplacer ni recompiler.

## Vault et Obsidian

Une règle : **tout ce que la box écrit dans le vault part sur sa forge**. La
gateway (`gateway/vaultsync.py`) regarde toutes les 30 secondes les dossiers
`sources/`, `originals/`, `daily/` et `knowledge/` du vault ; s'ils ont changé,
elle commite puis pousse vers `http://forgejo:3000/<BRAIN_USER>/<VAULT_REPO>.git`
avec le compte `BRAIN_USER` / `BRAIN_PASSWORD` du `.env`. Les dossiers sont
ajoutés avec `git add -f` : le `.gitignore` hérité du vault ignore encore
`daily/` et `knowledge/`. Rien d'autre que ces quatre dossiers n'est commité.

L'ordinateur de l'utilisateur garde un clone du même dépôt, ouvert dans
Obsidian (carte « Obsidian » de l'onglet Liens, et guide utilisateur). La box
écrit, l'ordinateur lit : si la forge reçoit d'autres commits, la gateway se
recale dessus avant de pousser ; s'ils touchent les mêmes fichiers, l'envoi est
suspendu et l'erreur s'affiche.

État de l'envoi : champ `vault` de `GET /health`
(`{"state": "ok" | "error" | "off", "error", "committed_at", "pushed_at"}`),
repris par la carte « Vault » de l'onglet État.

À savoir : un document retiré disparaît du vault et de l'index, mais reste dans
l'historique git de la forge et des clones.

## Sessions Claude Code

Une règle : **le poste envoie la fin de la conversation, la box la résume dans le
journal**. Un hook de Claude Code (`SessionEnd`, `PreCompact`) poste la fin du
fichier de session sur `POST /sessions` ; la gateway (`gateway/sessions.py`) en
extrait les 30 derniers échanges (15 000 caractères au plus) et les inscrit dans
la file des documents avec le type `session`. Le worker demande une entrée de
journal au modèle de texte (rôle `llm` des réglages, celui de LightRAG) et
l'ajoute à `daily/AAAA-MM-JJ.md` ; « rien à retenir » ne laisse aucune entrée.
La conversation quitte la base une fois résumée. Un échec (modèle injoignable,
crédit épuisé) laisse la session en `failed`, relançable comme un document.

Le hook et son installeur sont servis par la box (`gateway/static/`), sans
aucune dépendance sur le poste (Python 3.9, bibliothèque standard) :

```bash
curl -fsS http://memory.local/install/claude-code | python3 -
```

L'installeur écrit `~/.coeos/capture.py` et `~/.coeos/config.json`, puis ajoute
deux hooks à `~/.claude/settings.json` (sauvegarde horodatée, rien d'autre n'est
touché). `--uninstall` retire le tout, `--token` règle le jeton d'une box qui en
demande un. Le journal des envois est `~/.coeos/capture.log`.

## Wiki

Une règle : **chaque entrée du journal est compilée une fois dans le wiki**. Quand
la file est vide, le worker regarde (toutes les 5 minutes au plus) les journaux des
jours terminés ; un jour qui a des entrées pas encore compilées entre dans la file
des documents avec le type `wiki` et la liste de ces entrées (leurs empreintes,
dans `meta.entries`). Le traitement de la ligne est la compilation
(`gateway/wiki.py`) : le modèle de texte (rôle `llm`) reçoit l'index du wiki, les
articles existants qu'il a désignés et les entrées du jour, et répond par des
blocs balisés, un article neuf (`knowledge/concepts/<nom>.md`) ou un ajout à une
section d'un article existant. Le code vérifie chaque bloc (frontmatter, sections,
chemin), tient `sources` et `updated`, normalise le nom du fichier et réécrit
`knowledge/index.md`.

Ce qui en découle :

- **Tout ou rien.** Rien n'est écrit dans le vault avant la fin : un échec (modèle
  injoignable, réponse inutilisable deux fois de suite, plus de 12 minutes) laisse
  la ligne en `failed`, relançable, et le wiki intact.
- **Ajout seulement.** Le modèle crée un article ou ajoute à une section ; il ne
  réécrit ni ne supprime rien. Un article déjà là n'est pas récrit, un ajout déjà
  présent n'est pas répété.
- **Pas d'appel d'outil.** Le modèle répond en texte balisé. Mesuré sur la box :
  un article entier passé en argument JSON d'un outil casse le JSON avec un modèle
  modeste ; entre deux balises, il passe.
- **Une ligne `wiki` ne se retire pas** (`DELETE /inbox/<id>` rend 409) : retirée,
  ses entrées seraient compilées une seconde fois.
- **Le jour en cours attend minuit.** Un sujet revient souvent plusieurs fois dans
  la journée ; le jour est lu en entier, la dernière entrée fait foi.
- **Une fiche se corrige et se retire là où elle se lit** : le lecteur de la page
  (`PUT /note`, `DELETE /note`, fiches de `knowledge/concepts/` seulement). On
  corrige le texte, la box tient l'en-tête (`title` suit le titre `# `, `updated`
  passe au jour). Refusé pendant une compilation (409) et si la fiche a changé
  depuis sa lecture (empreinte `version` rendue par `GET /note`). Aucun outil MCP :
  un texte lu dans la mémoire ne doit pas pouvoir faire récrire ou effacer une fiche.
- **La box annonce ses sujets à la connexion.** Les titres des articles (les plus
  récents d'abord, 1 500 caractères au plus) s'ajoutent à la description de
  `memory_search` et aux instructions MCP, à chaque `tools/list` et `initialize`.
  Rien à installer côté client ; un client relit cette liste quand il se reconnecte.

Les articles sont courts par construction (un paragraphe, `## Key Points`,
`## Sources`) : le journal est la seule source, et un format plus long faisait
inventer du remplissage au modèle. Ils sont trouvés par `memory_search` et par la
recherche de la page comme les notes du journal.

## Porte d'entrée

La gateway accepte une entrée à la fois (fichier, URL ou texte) sur
`http://<BRAIN_HOST>/inbox`. Elle répond 202 tout de suite ; la conversion en
note Markdown et l'indexation dans LightRAG se font en arrière-plan.
Formats de fichier : PDF (OCR si scan), DOCX, PPTX, PNG, JPG, WebP, MD, TXT, HTML.

```bash
# Fichier (multipart)
curl -F "file=@rapport.pdf" -F "title=Rapport" http://<BRAIN_HOST>/inbox

# URL (JSON)
curl -H "Content-Type: application/json" \
     -d '{"url": "https://example.com/article"}' http://<BRAIN_HOST>/inbox

# Texte (JSON)
curl -H "Content-Type: application/json" \
     -d '{"text": "Une note a retenir", "title": "Ma note"}' http://<BRAIN_HOST>/inbox
```

Lire l'état d'une entrée (`id` renvoyé par la requête), lister les échecs,
relancer une entrée en échec :

```bash
curl http://<BRAIN_HOST>/inbox/<id>
curl "http://<BRAIN_HOST>/documents?status=failed"
curl -X POST http://<BRAIN_HOST>/inbox/<id>/retry
curl http://<BRAIN_HOST>/health
```

Supprimer un document, par son `id` :

```bash
curl -X DELETE http://<BRAIN_HOST>/inbox/<id>
```

La réponse (202) passe le document à l'état `deleting` : le worker le retire de
l'index LightRAG, puis supprime sa note et son original du vault, puis sa ligne
du catalogue. LightRAG supprime en arrière-plan et refuse quand il indexe : le
worker repasse toutes les quinze secondes jusqu'au bout. Un document en cours
de traitement répond 409. La suppression n'est pas offerte par MCP : un texte
lu en mémoire ne doit pas pouvoir faire effacer des documents.

Avec `ADMIN_OPEN` différent de `true`, ajouter `-H "X-Admin-Token: <token>"`
(contenu de `.admin-token`). Un fichier déjà reçu renvoie `"duplicate": true`.

## Page des documents

`http://<BRAIN_HOST>/` (port 80) ouvre la page pour chercher dans la mémoire, lire
une note, déposer des fichiers, coller une adresse ou une note, suivre leur
traitement, relancer un échec et retirer un document. Elle n'ajoute aucune route
d'écriture : elle appelle `/inbox` et `/documents`, et deux routes de lecture qui
servent les mêmes fonctions que les outils MCP : `GET /search?q=` (notes du wiki et
du journal, passages des documents) et `GET /note?path=` (une note du vault). Une
note s'ouvre par l'ancre `#note=<chemin>` : l'adresse d'une note se partage et le
bouton Précédent ferme le lecteur. Le Markdown est rendu sans HTML injecté. En
mode à jeton, elle demande le jeton de la box, le garde dans le navigateur et
l'envoie en `X-Admin-Token`. Les écritures (`POST /inbox`, relance, retrait)
refusent une requête qui ne vient pas du réseau local ou d'une page d'une autre
origine ; les lectures (`/documents`, `/search`, `/note`) suivent la même règle
d'hôte. La page elle-même se charge sans jeton, comme `/health`.

## Vidéos YouTube

Une adresse YouTube (`watch`, `youtu.be`, `shorts`, `embed`, `live`) déposée par
n'importe quelle porte (`/inbox`, page des documents, bouton du navigateur,
`memory_ingest`) devient une note : la transcription de la vidéo, tirée de ses
sous-titres, avec un lien horodaté par minute. Les sous-titres rédigés dans la
langue d'origine passent avant les automatiques ; rien n'est traduit. La vidéo
n'est pas téléchargée et le son n'est pas transcrit : une vidéo sans sous-titres
échoue avec ce motif. Toutes les formes d'adresse d'une même vidéo donnent un seul
document. Les sous-titres bruts sont archivés dans `originals/` (`transcription.json`).

La lecture passe par `youtube-transcript-api`, dont la version est nommée dans
`gateway/Dockerfile` : quand YouTube change et que les vidéos échouent avec
« Sous-titres illisibles », monter ce numéro et publier une version.

## Mémoire pour les harness (MCP)

La même gateway sert un serveur MCP sur `http://<BRAIN_HOST>/mcp` (HTTP, sans
session). Une seule adresse pour tous les harness ; les outils sont définis
sur la box, une mise à jour de la box les met à jour partout.

| Outil | Rôle |
|---|---|
| `memory_search` | cherche dans le wiki et le journal (mots-clés) et dans les documents importés (LightRAG) |
| `memory_read` | rend une note du vault en entier, par son chemin (`knowledge/`, `daily/`, `sources/`) |
| `memory_capture` | ajoute une entrée au journal du jour (`daily/AAAA-MM-JJ.md`) |
| `memory_ingest` | ajoute une page web, un document en ligne ou un texte : même file que `POST /inbox` |
| `news_sources` | actualités allumées seulement : liste les sites suivis, l'erreur éventuelle de chacun au dernier relevé, les centres d'intérêt |
| `news_add` | actualités allumées seulement : ajoute un site à suivre, par l'adresse du site ou celle de son flux (la box trouve et vérifie le flux) ; n'en retire aucun |

Claude Code (et tout harness qui parle MCP en HTTP) :

```bash
claude mcp add --transport http coeos-memory http://<BRAIN_HOST>/mcp
```

Claude Desktop (Chat, Cowork) ne joint pas une adresse du réseau local : y
installer l'extension `coeos-memory.mcpb` et renseigner « Adresse de la box
mémoire » (`http://<BRAIN_HOST>`). L'extension relaie alors chaque appel à la box.

Avec `ADMIN_OPEN` différent de `true`, le même jeton sert : en-tête
`X-Admin-Token` (`--header` pour Claude Code, « Jeton de la box » dans
l'extension). `/mcp` refuse un en-tête `Host` qui n'est ni une adresse IP, ni
un nom local (`*.local`, nom sans point), ni `BRAIN_HOST`, et toute requête
venue d'une page web d'une autre origine.

## Graphe de code

Module éteint par défaut, pour les projets de code. Allumé dans
l'administration (onglet Modèles, carte « Graphe de code »), il suit des dépôts
d'une forge git et ajoute deux outils au serveur MCP. Éteint, rien ne tourne
et les outils n'existent pas.

Réglages (`runtime/codegraph.json`, écrits par la page) : adresse de la forge,
jeton de lecture (jamais rendu par l'API ; vide pour des dépôts publics) et
liste des dépôts, un `Propriétaire/Dépôt` par ligne.

Chaque minute, la gateway demande à la forge le dernier commit de chaque
branche (`git ls-remote`). Pour une branche qui a bougé, elle clone ce commit,
lance `graphify update` (AST seulement, sans modèle) et range le graphe dans le
volume `graph-data` avec son commit. Une branche supprimée sur la forge perd
son graphe. Le graphe ne connaît que ce qui est poussé.

| Outil | Rôle |
|---|---|
| `graph_explain(depot, nom, branche)` | où vit un symbole, un fichier ou un nœud, et ses liens (appels, imports, contenus) |
| `graph_path(depot, a, b, branche)` | plus court chemin entre deux symboles ou fichiers |

`branche` est facultative (branche par défaut du dépôt). Chaque réponse
commence par le commit du graphe : l'agent le compare à son propre `HEAD` avant
de citer une ligne. Un dépôt ou une branche inconnus rendent une erreur qui
liste ceux qui sont suivis. Aucun agent ne déclenche une construction.

L'état (commit et date de chaque branche, erreurs) se lit dans la carte de
l'administration, ou sur `GET /graph/status` de la gateway.

graphify embarque numpy 2 : sur un hôte sous x86-64-v2 (Mac mini 2010), le
module est à laisser éteint. Non vérifié sur ce matériel ; éteint, graphify
n'est jamais lancé.

## Mises à jour

La box exécute une **version étiquetée** (`vX.Y.Z`) de ce dépôt. La page
d'administration (`http://<BRAIN_HOST>:8080`) lit toutes les six heures la
dernière étiquette publiée, annonce « Mise à jour disponible » et propose le
bouton **Mettre à jour**.

Ce que fait le bouton, dans un conteneur jetable `brain-updater` (même image
que l'admin, lancé sous le compte propriétaire du dossier) :

1. attend que la box ne travaille plus (indexation LightRAG, file de la gateway) ;
2. `git fetch --tags` puis `git checkout` de la nouvelle étiquette ;
3. `docker compose up -d --build` ;
4. vérifie la gateway, l'admin et LightRAG ; en cas d'échec, revient à la
   version précédente et reconstruit.

L'état est dans `.update-status.json`, le journal dans `.update.log`.

### Publier une version

```bash
git tag v0.3.0
git push origin main v0.3.0
```

Seules les étiquettes `vX.Y.Z` comptent ; la plus haute gagne. Une étiquette
publiée ne se déplace pas : corriger = publier la suivante.

### Activer les mises à jour sur une box

Une box installée par `git clone` les reçoit déjà : rien à faire. Un dossier
copié sans son `.git` se rattache une fois à la version publiée :

```bash
scripts/enable-updates.sh https://github.com/Odyssai-eu/coeos-brain.git
docker compose up -d --build admin
```

Pour suivre un dépôt privé (votre propre copie), donner son adresse SSH
(`git@…`) : le premier passage crée `.deploy-key` et affiche la clé publique, à
déclarer en lecture seule sur ce dépôt (GitHub : Settings, Deploy keys) ; le
second passage rattache le dossier.

Vérifier à la main, sans la page :

```bash
docker exec brain-admin python /app/update.py check
```

## Variables (.env)

| Variable | Défaut | Rôle |
|---|---|---|
| `BRAIN_HOST` | (obligatoire) | nom mDNS de la box, `<hostname>.local` (URLs de Forgejo). Pas d'IP : elle change avec le DHCP |
| `OPENROUTER_API_KEY` | (vide) | amorce du fournisseur OpenRouter au premier démarrage ; peut rester vide, les clés se règlent dans l'administration |
| `LLM_MODEL` | `openai/gpt-4o-mini` | LLM extraction + requête LightRAG |
| `BRAIN_USER` / `BRAIN_PASSWORD` | (obligatoire) / aléatoire | compte admin Forgejo créé par `setup.sh` |
| `VAULT_REPO` | `shared-memory` | nom du dépôt vault sur la forge |
| `FORGE_URL` | `http://forgejo:3000` | adresse de la forge vue de la gateway, pour l'envoi du vault |
| `VAULT_DIR` | (obligatoire pour la gateway) | chemin absolu du vault sur l'hôte, monté sur `/vault` dans la gateway |
| `POSTGRES_PASSWORD` | `brain` | mot de passe de Postgres ; la base n'est publiée sur aucun port |
| `WORKERS` | `1` | nombre de workers de conversion et d'indexation de la gateway |
| `OCR_MODEL` | (vide) | modèle vision pour l'OCR des scans et images ; vide = pas d'OCR |
| `OCR_URL` | `https://openrouter.ai/api/v1` | adresse compatible OpenAI pour l'OCR |

## Licence

Coeos Brain est distribué sous licence Apache 2.0 (`LICENSE`, `NOTICE`). Les
polices du wiki (`gateway/static/wiki/`) sont sous SIL Open Font License 1.1.
Les logiciels que Docker télécharge à l'installation (Forgejo, LightRAG,
PostgreSQL…) gardent leur propre licence.
