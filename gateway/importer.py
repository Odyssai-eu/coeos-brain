"""Reprise d une memoire existante (journal et wiki) dans le vault de la box.

Une regle : ce qui est repris est deja compile, la box ne le recompile pas et
n ecrase rien. Le dossier source a la forme du vault (`daily/AAAA-MM-JJ.md`,
`knowledge/**/*.md`), par exemple le depot shared-memory.

- Journal : chaque jour absent du vault y est copie. Ses entrees sont d abord
  inscrites comme compilees (une ligne wiki close, meme empreinte que
  wiki.enqueue_due) : sans cela le wiki de nuit recompilerait tout l historique
  en doublon des articles repris.
- Wiki : chaque article absent du vault y est copie tel quel. L index du wiki
  est ensuite recalcule. `knowledge/index.md` et `knowledge/log.md` de la
  source ne sont pas repris.
- Un fichier deja present dans le vault n est jamais remplace : il est compte
  dans `ignores`.

La synchronisation du vault envoie ensuite le tout sur la forge, comme pour
tout ce que la box ecrit.

Lance par scripts/import-memory.sh, dans le conteneur de la passerelle :
    python importer.py /brain/import/<dossier>
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import config
import wiki

_DAY_FILE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.md$")
SKIP = {"index.md", "log.md"}


def _days(src: Path) -> list[Path]:
    daily = src / "daily"
    if not daily.is_dir():
        return []
    return sorted(p for p in daily.iterdir() if p.is_file() and _DAY_FILE.match(p.name))


def _articles(src: Path) -> list[Path]:
    root = src / "knowledge"
    if not root.is_dir():
        return []
    found = []
    for path in sorted(root.rglob("*.md")):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if len(rel.parts) == 1 and rel.name in SKIP:
            continue
        found.append(path)
    return found


def _copy(path: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".import")
    shutil.copyfile(path, tmp)
    tmp.replace(dest)


def run(src: Path) -> dict:
    import db

    if not src.is_dir():
        raise SystemExit(f"dossier source introuvable : {src}")
    vault = config.VAULT_DIR
    report = {"journaux": 0, "entrees": 0, "articles": 0, "ignores": [], "illisibles": []}

    for path in _days(src):
        dest = vault / "daily" / path.name
        if dest.exists():
            report["ignores"].append(f"daily/{path.name}")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            report["illisibles"].append(f"daily/{path.name}")
            continue
        day = _DAY_FILE.match(path.name).group(1)
        ids = [fp for fp, _ in wiki.entries(day, text)]
        if ids:
            # D abord inscrire, ensuite copier : le wiki de nuit ne voit jamais
            # un jour repris dont les entrees seraient encore a compiler.
            db.record_compiled(config.DEFAULT_SPACE, wiki.wiki_sha(day, ids),
                               f"daily/{path.name}", f"Reprise du {day}",
                               {"day": day, "entries": ids, "imported": True})
        _copy(path, dest)
        report["journaux"] += 1
        report["entrees"] += len(ids)

    root = src / "knowledge"
    for path in _articles(src):
        rel = path.relative_to(root).as_posix()
        dest = vault / "knowledge" / rel
        if dest.exists():
            report["ignores"].append(f"knowledge/{rel}")
            continue
        _copy(path, dest)
        report["articles"] += 1

    if report["articles"]:
        wiki.write_index()
    return report


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage : python importer.py <dossier-source>", file=sys.stderr)
        return 2
    print(json.dumps(run(Path(argv[1])), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
