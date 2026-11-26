"""Registre des sources de données de DataTalk.

Une « source » est une base interrogeable : un fichier SQLite, un serveur
PostgreSQL ou MySQL, un serveur MongoDB ou un export JSON MongoDB.
Le registre est persisté dans data/sources.json (ignoré par git : il peut
contenir des mots de passe, qui ne sont jamais renvoyés à l'interface).

Chaque source a son dossier data/sources/<id>/ : documentation du schéma
(docs.json) et, pour une source importée, la base (data.db / data.json).
"""

from __future__ import annotations

import re
import shutil
import threading
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..tools.catalog_tools import DATA_DIR, DataSourceUnavailable, _write_json, load_json, mask_uri

SOURCES_FILE = DATA_DIR / "sources.json"
SOURCES_DIR = DATA_DIR / "sources"

KINDS = ("sqlite", "postgres", "mysql", "mongodb")
FAMILY = {"sqlite": "sql", "postgres": "sql", "mysql": "sql", "mongodb": "mongo"}
KIND_LABELS = {"sqlite": "SQLite", "postgres": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB"}

_lock = threading.RLock()


@dataclass
class Source:
    id: str
    name: str
    kind: str
    config: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    enabled: bool = True          # désactivée : conservée, mais ignorée par le routeur, le planificateur et le RAG

    @property
    def family(self) -> str:
        return FAMILY[self.kind]

    @property
    def label(self) -> str:
        return KIND_LABELS[self.kind]

    @property
    def folder(self) -> Path:
        return SOURCES_DIR / self.id

    @property
    def docs_path(self) -> Path:
        return self.folder / "docs.json"

    def file_path(self, key: str = "path") -> Path | None:
        """Chemin d'un fichier de la source (SQLite, export JSON) : absolu, ou relatif à data/."""
        raw = self.config.get(key)
        if not raw:
            return None
        path = Path(raw)
        return path if path.is_absolute() else (DATA_DIR / path).resolve()

    def docs(self) -> dict[str, Any]:
        default = {"tables": []} if self.family == "sql" else {"collections": []}
        return load_json(self.docs_path, default)

    def containers(self) -> list[dict[str, Any]]:
        """Tables (SQL) ou collections (MongoDB) documentées."""
        docs = self.docs()
        return docs.get("tables", []) if self.family == "sql" else docs.get("collections", [])

    def is_ready(self) -> bool:
        return bool(self.containers())

    def public(self) -> dict[str, Any]:
        """Description sans secret, pour l'interface."""
        cfg = self.config
        if self.kind == "sqlite":
            location = Path(cfg.get("path", "")).name
        elif self.kind == "mongodb":
            location = (f"{mask_uri(cfg['uri'])} · base {cfg.get('database')}" if cfg.get("uri")
                        else f"export JSON · {Path(cfg.get('file', '')).name}")
        else:
            location = mask_uri(cfg.get("url", ""))
        docs = self.docs()
        containers = self.containers()
        return {
            "id": self.id, "name": self.name, "kind": self.kind, "kind_label": self.label,
            "family": self.family, "location": location, "created_at": self.created_at,
            "ready": bool(containers), "enabled": self.enabled,
            "analyzed_at": docs.get("analyzed_at"), "error": docs.get("error"),
            "containers": [
                {"name": c.get("name"),
                 "fields": len(c.get("columns") or c.get("fields") or []),
                 "rows": c.get("row_count", c.get("document_count"))}
                for c in containers
            ],
        }


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read() -> list[Source]:
    payload = load_json(SOURCES_FILE, {"sources": []})
    items = payload.get("sources", []) if isinstance(payload, dict) else []
    out = []
    for item in items:
        if isinstance(item, dict) and item.get("kind") in KINDS and item.get("id"):
            out.append(Source(id=item["id"], name=item.get("name") or item["id"], kind=item["kind"],
                              config=item.get("config") or {}, created_at=item.get("created_at", ""),
                              enabled=bool(item.get("enabled", True))))
    return out


def _write(sources: list[Source]) -> None:
    _write_json(SOURCES_FILE, {"sources": [asdict(s) for s in sources]})


def registry_exists() -> bool:
    return SOURCES_FILE.exists()


def list_sources() -> list[Source]:
    with _lock:
        return _read()


def ready_sources() -> list[Source]:
    """Sources ACTIVES et documentées (analysées avec succès) : les seules proposées au LLM."""
    return [s for s in list_sources() if s.enabled and s.is_ready()]


def set_enabled(source_id: str, enabled: bool) -> Source:
    """Active ou désactive une source (elle reste enregistrée, avec sa documentation)."""
    with _lock:
        sources = _read()
        for s in sources:
            if s.id == source_id:
                s.enabled = enabled
                _write(sources)
                return s
    raise DataSourceUnavailable(f"Source inconnue : {source_id!r}.")


def get_source(source_id: str) -> Source:
    for source in list_sources():
        if source.id == source_id:
            return source
    raise DataSourceUnavailable(f"Source inconnue : {source_id!r}.")


def slugify(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return (text or "source")[:40]


def add_source(name: str, kind: str, config: dict[str, Any], source_id: str | None = None) -> Source:
    """Ajoute une source au registre (sans l'analyser). L'identifiant est dérivé du nom."""
    if kind not in KINDS:
        raise ValueError(f"Type de base inconnu : {kind!r} (attendu : {', '.join(KINDS)}).")
    name = (name or "").strip() or KIND_LABELS[kind]
    with _lock:
        sources = _read()
        taken = {s.id for s in sources}
        base = slugify(source_id or name)
        new_id, n = base, 2
        while new_id in taken:
            new_id, n = f"{base}_{n}", n + 1
        source = Source(id=new_id, name=name, kind=kind, config=config, created_at=_now())
        sources.append(source)
        _write(sources)
        source.folder.mkdir(parents=True, exist_ok=True)
        return source


def update_source(source: Source) -> None:
    with _lock:
        sources = [source if s.id == source.id else s for s in _read()]
        _write(sources)


def remove_source(source_id: str) -> None:
    """Retire la source du registre et supprime son dossier (documentation, fichier importé).
    Une base SQLite ou un export référencé hors de data/sources/ n'est jamais supprimé."""
    with _lock:
        sources = _read()
        if not any(s.id == source_id for s in sources):
            raise DataSourceUnavailable(f"Source inconnue : {source_id!r}.")
        _write([s for s in sources if s.id != source_id])
        folder = SOURCES_DIR / source_id
        if folder.resolve().parent == SOURCES_DIR.resolve() and folder.exists():
            shutil.rmtree(folder)


def save_docs(source: Source, docs: dict[str, Any]) -> None:
    _write_json(source.docs_path, {**docs, "analyzed_at": _now()})
