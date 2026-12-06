"""Catalogue et file de travaux, dans Postgres.

Toutes les lignes rendues sont des dict : colonnes de `documents` plus la clé
`space` (slug de l'espace). Pool créé paresseusement, jamais à l'import.
Requêtes paramétrées uniquement.
"""
from __future__ import annotations

import threading
import uuid
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

import config

STATUSES = ("queued", "processing", "done", "failed", "deleting")

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS spaces (
      id serial PRIMARY KEY,
      slug text UNIQUE NOT NULL,
      name text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now()
    )""",
    """CREATE TABLE IF NOT EXISTS documents (
      id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
      space_id int NOT NULL REFERENCES spaces(id),
      sha256 text NOT NULL,
      kind text NOT NULL CHECK (kind IN ('file','url','text','session','wiki')),
      origin text NOT NULL,
      title text NOT NULL,
      status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','processing','done','failed','deleting')),
      error text,
      attempts int NOT NULL DEFAULT 0,
      original_path text,
      source_path text,
      rag_track text,
      meta jsonb NOT NULL DEFAULT '{}',
      created_at timestamptz NOT NULL DEFAULT now(),
      updated_at timestamptz NOT NULL DEFAULT now(),
      locked_at timestamptz,
      UNIQUE (space_id, sha256)
    )""",
    "CREATE INDEX IF NOT EXISTS documents_queue ON documents (created_at) WHERE status = 'queued'",
    "CREATE INDEX IF NOT EXISTS documents_recent ON documents (space_id, created_at DESC)",
    "INSERT INTO spaces (slug, name) VALUES ('perso', 'Personnel') ON CONFLICT DO NOTHING",
    # Bases deja creees : le CHECK de status doit accepter 'deleting'. Rejouable, et
    # sans effet (ni verrou, ni relecture de la table) quand c'est deja le cas.
    """DO $$
    BEGIN
      IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'documents_status_check'
           AND conrelid = 'documents'::regclass
           AND position('deleting' in pg_get_constraintdef(oid)) > 0
      ) THEN
        ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_status_check;
        ALTER TABLE documents ADD CONSTRAINT documents_status_check
          CHECK (status IN ('queued','processing','done','failed','deleting'));
      END IF;
    END $$""",
    # Meme chose pour kind : 'session' (fin de conversation a resumer dans le journal).
    """DO $$
    BEGIN
      IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'documents_kind_check'
           AND conrelid = 'documents'::regclass
           AND position('session' in pg_get_constraintdef(oid)) > 0
      ) THEN
        ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_kind_check;
        ALTER TABLE documents ADD CONSTRAINT documents_kind_check
          CHECK (kind IN ('file','url','text','session','wiki'));
      END IF;
    END $$""",
    # Meme chose pour 'wiki' (compilation d un jour du journal dans le wiki). Une base
    # qui a deja 'session' sans 'wiki' est reprise ici ; une base neuve passe par les
    # deux blocs sans effet.
    """DO $$
    BEGIN
      IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
         WHERE conname = 'documents_kind_check'
           AND conrelid = 'documents'::regclass
           AND position('wiki' in pg_get_constraintdef(oid)) > 0
      ) THEN
        ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_kind_check;
        ALTER TABLE documents ADD CONSTRAINT documents_kind_check
          CHECK (kind IN ('file','url','text','session','wiki'));
      END IF;
    END $$""",
]

_SELECT_DOC = (
    "SELECT d.*, s.slug AS space FROM documents d "
    "JOIN spaces s ON s.id = d.space_id"
)

# Un seul statement : la sous-requête verrouille la ligne (SKIP LOCKED), la CTE la
# passe en 'processing', la jointure ajoute le slug de l'espace.
_CLAIM_SQL = """
WITH claimed AS (
  UPDATE documents
     SET status = 'processing',
         locked_at = now(),
         attempts = attempts + 1,
         error = NULL,
         updated_at = now()
   WHERE id = (
     SELECT id FROM documents
      WHERE status = 'queued'
      ORDER BY created_at
      LIMIT 1
      FOR UPDATE SKIP LOCKED
   )
  RETURNING *
)
SELECT c.*, s.slug AS space
  FROM claimed c
  JOIN spaces s ON s.id = c.space_id
"""

# Meme forme que _CLAIM_SQL, pour les suppressions. updated_at n'est pas touché.
_CLAIM_DELETING_SQL = """
WITH claimed AS (
  UPDATE documents
     SET locked_at = now(),
         attempts = attempts + 1
   WHERE id = (
     SELECT id FROM documents
      WHERE status = 'deleting'
        AND (locked_at IS NULL
             OR locked_at < now() - make_interval(secs => %s))
      ORDER BY updated_at
      LIMIT 1
      FOR UPDATE SKIP LOCKED
   )
  RETURNING *
)
SELECT c.*, s.slug AS space
  FROM claimed c
  JOIN spaces s ON s.id = c.space_id
"""

_pool: ConnectionPool | None = None
_pool_lock = threading.Lock()


def pool() -> ConnectionPool:
    """Pool de connexions, créé à la première utilisation."""
    global _pool
    with _pool_lock:
        if _pool is None:
            _pool = ConnectionPool(
                conninfo=config.DATABASE_URL,
                min_size=1,
                max_size=config.WORKERS + 4,
                kwargs={"autocommit": True, "row_factory": dict_row},
                open=True,
            )
        return _pool


def _uid(doc_id: Any) -> str | None:
    """Identifiant canonique, ou None si ce n'est pas un UUID."""
    try:
        return str(uuid.UUID(str(doc_id)))
    except (ValueError, TypeError, AttributeError):
        return None


def _uid_or_raise(doc_id: Any) -> str:
    uid = _uid(doc_id)
    if uid is None:
        raise ValueError("identifiant de document invalide")
    return uid


def _one(conn: psycopg.Connection, where: str, params: tuple) -> dict | None:
    # `where` vient du code, jamais d'une valeur utilisateur ; les valeurs passent en params.
    return conn.execute(f"{_SELECT_DOC} {where}", params).fetchone()


def init_schema() -> None:
    with pool().connection() as conn:
        for statement in _SCHEMA:
            conn.execute(statement)


def ping() -> bool:
    try:
        with pool().connection() as conn:
            conn.execute("SELECT 1").fetchone()
        return True
    except Exception:
        return False


def find(space: str, sha256: str) -> dict | None:
    with pool().connection() as conn:
        return _one(conn, "WHERE s.slug = %s AND d.sha256 = %s", (space, sha256))


def enqueue(space: str, kind: str, origin: str, title: str, sha256: str,
            original_path: str | None = None,
            meta: dict | None = None) -> tuple[dict, bool]:
    """Ajoute une entrée en file. Doublon (space, sha256) : ligne existante, False."""
    with pool().connection() as conn:
        sp = conn.execute("SELECT id FROM spaces WHERE slug = %s", (space,)).fetchone()
        if sp is None:
            raise KeyError(space)
        inserted = conn.execute(
            """INSERT INTO documents (space_id, sha256, kind, origin, title, original_path, meta)
               VALUES (%s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (space_id, sha256) DO NOTHING
               RETURNING id""",
            (sp["id"], sha256, kind, origin, title, original_path, Jsonb(meta or {})),
        ).fetchone()
        if inserted is not None:
            row = _one(conn, "WHERE d.id = %s", (inserted["id"],))
            return row, True
        existing = _one(conn, "WHERE s.slug = %s AND d.sha256 = %s", (space, sha256))
        if existing is None:
            raise RuntimeError("doublon introuvable apres conflit")
        return existing, False


def get(doc_id: str) -> dict | None:
    uid = _uid(doc_id)
    if uid is None:
        return None
    with pool().connection() as conn:
        return _one(conn, "WHERE d.id = %s", (uid,))


def list_documents(status: str | list[str] | tuple[str, ...] | None = None,
                   space: str | None = None,
                   limit: int = 50, offset: int = 0) -> list[dict]:
    """Documents les plus recents d'abord. status : un statut, une liste de statuts
    (None ou liste vide : pas de filtre)."""
    clauses: list[str] = []
    params: list[Any] = []
    if isinstance(status, str):
        status = [status]
    if status:
        clauses.append("d.status = ANY(%s)")
        params.append(list(status))
    if space is not None:
        clauses.append("s.slug = %s")
        params.append(space)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = f"{_SELECT_DOC} {where} ORDER BY d.created_at DESC, d.id LIMIT %s OFFSET %s"
    params.extend([max(1, min(int(limit), 200)), max(0, int(offset))])
    with pool().connection() as conn:
        return conn.execute(sql, tuple(params)).fetchall()


def counts() -> dict[str, int]:
    result = {status: 0 for status in STATUSES}
    with pool().connection() as conn:
        rows = conn.execute(
            "SELECT status, count(*) AS n FROM documents GROUP BY status").fetchall()
    for row in rows:
        result[row["status"]] = int(row["n"])
    return result


def claim() -> dict | None:
    """Prend le plus ancien 'queued' et le passe en 'processing'. None si file vide."""
    with pool().connection() as conn:
        return conn.execute(_CLAIM_SQL).fetchone()


def set_paths(doc_id: str, *, title: str | None = None, source_path: str | None = None,
              original_path: str | None = None) -> None:
    """Ne change que les arguments non None."""
    uid = _uid_or_raise(doc_id)
    sets = ["updated_at = now()"]
    params: list[Any] = []
    if title is not None:
        sets.append("title = %s")
        params.append(title)
    if source_path is not None:
        sets.append("source_path = %s")
        params.append(source_path)
    if original_path is not None:
        sets.append("original_path = %s")
        params.append(original_path)
    params.append(uid)
    with pool().connection() as conn:
        conn.execute(f"UPDATE documents SET {', '.join(sets)} WHERE id = %s", tuple(params))


def finish(doc_id: str, rag_track: str | None = None) -> None:
    uid = _uid_or_raise(doc_id)
    with pool().connection() as conn:
        conn.execute(
            """UPDATE documents
                  SET status = 'done',
                      locked_at = NULL,
                      rag_track = COALESCE(%s, rag_track),
                      updated_at = now()
                WHERE id = %s""",
            (rag_track, uid),
        )


def finish_session(doc_id: str, outcome: str, daily: str | None) -> None:
    """Clot une session resumee : le texte de la conversation quitte la base, il ne
    reste que l issue ('entry' ou 'nothing') et le journal ou l entree a ete ecrite."""
    uid = _uid_or_raise(doc_id)
    with pool().connection() as conn:
        conn.execute(
            """UPDATE documents
                  SET status = 'done',
                      locked_at = NULL,
                      meta = (meta - 'context') || %s,
                      updated_at = now()
                WHERE id = %s""",
            (Jsonb({"outcome": outcome, "daily": daily}), uid),
        )


def wiki_entries() -> set[str]:
    """Empreintes des entrees du journal deja confiees a une ligne wiki, quel que
    soit son statut : une entree n est confiee qu une fois."""
    with pool().connection() as conn:
        rows = conn.execute(
            "SELECT meta->'entries' AS entries FROM documents WHERE kind = 'wiki'").fetchall()
    empreintes: set[str] = set()
    for row in rows:
        entries = row["entries"]
        if isinstance(entries, list):
            empreintes.update(e for e in entries if isinstance(e, str))
    return empreintes


def record_compiled(space: str, sha256: str, origin: str, title: str, meta: dict) -> bool:
    """Ligne wiki creee deja close : les entrees d un journal importe, compilees
    ailleurs. Le meme sha256 que wiki.enqueue_due : jamais remises en file.
    Rend False si la ligne existait deja."""
    with pool().connection() as conn:
        sp = conn.execute("SELECT id FROM spaces WHERE slug = %s", (space,)).fetchone()
        if sp is None:
            raise KeyError(space)
        inserted = conn.execute(
            """INSERT INTO documents (space_id, sha256, kind, origin, title, status, meta)
               VALUES (%s, %s, 'wiki', %s, %s, 'done', %s)
               ON CONFLICT (space_id, sha256) DO NOTHING
               RETURNING id""",
            (sp["id"], sha256, origin, title, Jsonb(meta)),
        ).fetchone()
        return inserted is not None


def finish_wiki(doc_id: str, result: dict) -> None:
    """Clot une compilation du wiki : le bilan (crees, completes, refus) rejoint la ligne."""
    uid = _uid_or_raise(doc_id)
    with pool().connection() as conn:
        conn.execute(
            """UPDATE documents
                  SET status = 'done',
                      locked_at = NULL,
                      meta = meta || %s,
                      updated_at = now()
                WHERE id = %s""",
            (Jsonb(result), uid),
        )


def fail(doc_id: str, error: str) -> None:
    uid = _uid_or_raise(doc_id)
    with pool().connection() as conn:
        conn.execute(
            """UPDATE documents
                  SET status = 'failed',
                      locked_at = NULL,
                      error = %s,
                      updated_at = now()
                WHERE id = %s""",
            (str(error)[:2000], uid),
        )


def retry(doc_id: str) -> bool:
    """'failed' -> 'queued'. True si la ligne a changé."""
    uid = _uid(doc_id)
    if uid is None:
        return False
    with pool().connection() as conn:
        cur = conn.execute(
            """UPDATE documents
                  SET status = 'queued', updated_at = now()
                WHERE id = %s AND status = 'failed'""",
            (uid,),
        )
        return cur.rowcount == 1


def requeue_stale(minutes: int = 30) -> int:
    """'processing' verrouillés depuis plus de `minutes` -> 'queued'. Rend le nombre."""
    with pool().connection() as conn:
        cur = conn.execute(
            """UPDATE documents
                  SET status = 'queued', locked_at = NULL, updated_at = now()
                WHERE status = 'processing'
                  AND locked_at < now() - make_interval(mins => %s)""",
            (int(minutes),),
        )
        return cur.rowcount


def mark_deleting(doc_id: str) -> dict | None:
    """'queued', 'done' ou 'failed' -> 'deleting'. Rend la ligne si elle est 'deleting'
    (ou vient de l'être), None si elle est 'processing', inconnue ou mal formée."""
    uid = _uid(doc_id)
    if uid is None:
        return None
    with pool().connection() as conn:
        conn.execute(
            """UPDATE documents
                  SET status = 'deleting',
                      locked_at = NULL,
                      error = NULL,
                      attempts = 0,
                      updated_at = now()
                WHERE id = %s AND status IN ('queued', 'done', 'failed')""",
            (uid,),
        )
        return _one(conn, "WHERE d.id = %s AND d.status = 'deleting'", (uid,))


def claim_deleting(retry_seconds: int = 15) -> dict | None:
    """Prend le plus ancien 'deleting' non verrouillé (ou verrouillé depuis plus de
    `retry_seconds`). None s'il n'y en a pas."""
    with pool().connection() as conn:
        return conn.execute(_CLAIM_DELETING_SQL, (int(retry_seconds),)).fetchone()


def delete_error(doc_id: str, error: str) -> None:
    """Note l'erreur d'une tentative de suppression ; le statut reste 'deleting'."""
    uid = _uid_or_raise(doc_id)
    with pool().connection() as conn:
        conn.execute(
            """UPDATE documents
                  SET error = %s,
                      updated_at = now()
                WHERE id = %s AND status = 'deleting'""",
            (str(error)[:1000], uid),
        )


def remove(doc_id: str) -> bool:
    """Supprime la ligne si elle est 'deleting'. True si une ligne a été supprimée."""
    uid = _uid(doc_id)
    if uid is None:
        return False
    with pool().connection() as conn:
        cur = conn.execute(
            "DELETE FROM documents WHERE id = %s AND status = 'deleting'", (uid,))
        return cur.rowcount == 1
