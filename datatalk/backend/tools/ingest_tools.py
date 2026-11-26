"""Ingestion : ajout et analyse des sources, correspondances entre bases.

Chaîne complète  ajout d'une source → analyse → documentation → correspondances :

  1. ajout : fichier SQLite ou export JSON MongoDB importé, ou serveur (PostgreSQL,
     MySQL, MongoDB) dont la connexion est testée avant l'enregistrement ;
  2. documentation structurée du schéma de chaque source (adaptateur de la source) ;
  3. détection des correspondances entre DEUX sources quelconques, à partir des noms
     ET des valeurs : un échantillon de clés d'un côté est recherché dans TOUTE la
     colonne de l'autre côté. Les correspondances détectées sont seulement PROPOSÉES :
     l'utilisateur les confirme avant qu'elles servent à relier deux bases ;
  4. invalidation de l'index RAG.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from itertools import combinations
from pathlib import Path
from typing import Any

from ..rag.retriever import reset_index
from ..sources.adapters import forget_engine, get_adapter, normalize_sql_url
from ..sources.registry import (
    KINDS,
    Source,
    add_source,
    get_source,
    list_sources,
    registry_exists,
    remove_source,
    save_docs,
    update_source,
)
from .catalog_tools import (
    LEGACY_MONGO_CONNECTION,
    LEGACY_MONGO_DATA,
    LEGACY_SQLITE_DB,
    DataSourceUnavailable,
    _write_json,
    load_all_mappings,
    load_json,
    mapping_is_valid,
    normalize_key,
    NORMALIZE_MODES,
    same_link,
    save_mappings,
)
from .mongo_tools import validate_mongo_payload
from .naming import NON_KEY_TYPES, key_like, signature, singular
from .sql_tools import analyze_sqlite_schema

SQLITE_MAGIC = b"SQLite format 3\x00"
KEY_SAMPLE = 500            # valeurs de clé échantillonnées de chaque côté
MIN_OVERLAP = 0.5           # en dessous, aucune proposition
_MONGO_NON_KEY = {"array", "object", "date", "boolean", "double", "float", "decimal", "null"}

_analysis_lock = threading.Lock()
bootstrap_state: dict[str, Any] = {"running": False, "message": None}


# ---------------------------------------------------------------------------
# Analyse
# ---------------------------------------------------------------------------

def analyze_source(source: Source) -> dict[str, Any]:
    """Documente une source. En cas d'échec, la documentation garde l'erreur (source « non prête »)."""
    try:
        docs = get_adapter(source).analyze()
    except (DataSourceUnavailable, ValueError) as exc:
        save_docs(source, {"database": source.kind, "tables" if source.family == "sql" else "collections": [],
                           "error": str(exc)})
        raise
    save_docs(source, docs)
    return docs


def analyze_workspace(source_ids: list[str] | None = None) -> dict[str, Any]:
    """(Ré)analyse les sources (toutes par défaut), puis les correspondances et l'index RAG.
    Une source injoignable n'empêche pas l'analyse des autres : son erreur est conservée."""
    with _analysis_lock:
        errors = {}
        for source in list_sources():
            if source_ids is None or source.id in source_ids:
                forget_engine(source.id)
                try:
                    analyze_source(source)
                except (DataSourceUnavailable, ValueError) as exc:
                    errors[source.id] = str(exc)
        refresh_mappings()
        reset_index()
        return {**summary(), "errors": errors}


def summary() -> dict[str, Any]:
    return {"sources": [s.public() for s in list_sources()], "mappings": load_all_mappings()}


# ---------------------------------------------------------------------------
# Ajout / suppression de sources
# ---------------------------------------------------------------------------

def validate_sqlite_file(path: Path) -> None:
    """Lève ValueError si le fichier n'est pas une base SQLite exploitable."""
    with path.open("rb") as handle:
        if handle.read(16) != SQLITE_MAGIC:
            raise ValueError("Ce fichier n'est pas une base SQLite valide.")
    try:
        tables = analyze_sqlite_schema(path)["tables"]
    except Exception as exc:
        raise ValueError(f"Base SQLite illisible : {exc}") from exc
    if not tables:
        raise ValueError("La base SQLite ne contient aucune table.")


def _finish_new_source(source: Source) -> dict[str, Any]:
    """Analyse la source qui vient d'être ajoutée ; si l'analyse échoue, la source est retirée."""
    try:
        analyze_source(source)
    except (DataSourceUnavailable, ValueError):
        remove_source(source.id)
        forget_engine(source.id)
        raise
    refresh_mappings()
    reset_index()
    return {"source": get_source(source.id).public(), **summary()}


def add_uploaded_sqlite(name: str, uploaded: Path) -> dict[str, Any]:
    """Installe une base SQLite reçue (déjà écrite dans `uploaded`) comme nouvelle source."""
    validate_sqlite_file(uploaded)
    source = add_source(name or uploaded.stem, "sqlite", {})
    target = source.folder / "data.db"
    shutil.move(str(uploaded), str(target))
    source.config = {"path": str(target.relative_to(target.parents[2]))}   # relatif à data/
    update_source(source)
    return _finish_new_source(source)


def add_uploaded_mongo(name: str, payload: Any) -> dict[str, Any]:
    """Installe un export JSON {collection: [documents]} comme nouvelle source MongoDB (moteur embarqué)."""
    payload = validate_mongo_payload(payload)
    source = add_source(name or "MongoDB (export)", "mongodb", {})
    target = source.folder / "data.json"
    _write_json(target, payload)
    source.config = {"file": str(target.relative_to(target.parents[2]))}
    update_source(source)
    return _finish_new_source(source)


def add_server_source(kind: str, name: str, url: str | None = None, uri: str | None = None,
                      database: str | None = None) -> dict[str, Any]:
    """Connecte un serveur existant (lecture seule) : la connexion est testée avant l'enregistrement."""
    if kind not in KINDS or kind == "sqlite":
        raise ValueError("Type de serveur attendu : postgres, mysql ou mongodb.")
    if kind == "mongodb":
        if not uri or not database:
            raise ValueError("Pour MongoDB, l'URI (mongodb://…) et le nom de la base sont obligatoires.")
        config = {"uri": uri.strip(), "database": database.strip()}
    else:
        if not url:
            raise ValueError("L'URL de connexion est obligatoire (ex. postgresql://utilisateur:motdepasse@hôte:5432/base).")
        config = {"url": normalize_sql_url(kind, url)}
    probe = Source(id="__test__", name=name, kind=kind, config=config)
    try:
        get_adapter(probe).test()
    finally:
        forget_engine("__test__")
    return _finish_new_source(add_source(name, kind, config))


def delete_source(source_id: str) -> dict[str, Any]:
    """Retire une source, ses correspondances et sa documentation (la base elle-même n'est jamais touchée)."""
    remove_source(source_id)
    forget_engine(source_id)
    kept = [m for m in load_all_mappings()
            if source_id not in (m["left"]["source"], m["right"]["source"])]
    save_mappings(kept)
    reset_index()
    return summary()


# ---------------------------------------------------------------------------
# Détection des correspondances entre deux sources
# ---------------------------------------------------------------------------

def _numeric_only(values: list[Any]) -> bool:
    keys = [normalize_key(v) for v in values]
    return bool(keys) and all(k is not None and k.lstrip("-").isdigit() for k in keys)


def _key_candidates(source: Source) -> list[dict[str, Any]]:
    """Colonnes / champs qui peuvent servir de clé de jointure."""
    out = []
    for container in source.containers():
        name = container.get("name", "")
        if source.family == "sql":
            fk_cols = {fk.get("column") for fk in container.get("foreign_keys", [])}
            for col in container.get("columns", []):
                ctype = str(col.get("type") or "").upper()
                if any(t in ctype for t in NON_KEY_TYPES):
                    continue
                if col.get("primary_key") or col["name"] in fk_cols or key_like(col["name"]):
                    out.append({"source": source.id, "container": name, "key": col["name"],
                                "sig": signature(col["name"], name)})
        else:
            fields = {f.get("name"): str(f.get("type") or "").lower() for f in container.get("fields", [])}
            for field, ftype in fields.items():
                if not field or field == "_id" or ftype in _MONGO_NON_KEY:
                    continue
                parts = field.split(".")
                if any(fields.get(".".join(parts[:i])) == "array" for i in range(1, len(parts))):
                    continue        # champ à l'intérieur d'un tableau : pas une clé de jointure simple
                if key_like(parts[-1]) or key_like(field):
                    out.append({"source": source.id, "container": name, "key": field,
                                "sig": signature(parts[-1], name)})
    return out


def suggest_mappings(sources: list[Source]) -> list[dict[str, Any]]:
    """Propose des correspondances (source.conteneur.clé ↔ source.conteneur.clé) quand les noms
    se ressemblent ET que les valeurs se recoupent réellement.

    Recoupement : KEY_SAMPLE valeurs distinctes d'un côté sont recherchées dans TOUTE la colonne
    de l'autre côté (et réciproquement) ; on garde le meilleur des deux sens. Comparer deux
    échantillons entre eux ratait les liens sur les grandes tables (12 000 clients)."""
    adapters = {s.id: get_adapter(s) for s in sources}
    candidates = {s.id: _key_candidates(s) for s in sources}
    samples: dict[tuple[str, str, str], list[Any]] = {}

    def sample(c: dict[str, Any]) -> list[Any]:
        ident = (c["source"], c["container"], c["key"])
        if ident not in samples:
            try:
                samples[ident] = adapters[c["source"]].key_values(c["container"], c["key"], KEY_SAMPLE)
            except Exception:
                samples[ident] = []
        return samples[ident]

    def coverage(values: list[Any], target: dict[str, Any]) -> float:
        if not values:
            return 0.0
        try:
            found = adapters[target["source"]].count_matches(target["container"], target["key"], values)
        except Exception:
            return 0.0
        return min(1.0, found / len(values))

    best: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for a, b in combinations(sources, 2):
        for ca in candidates[a.id]:
            for cb in candidates[b.id]:
                shared = ca["sig"] & cb["sig"]
                va, vb = sample(ca), sample(cb)
                if not va or not vb:
                    continue
                numeric = _numeric_only(va) and _numeric_only(vb)
                if not shared:
                    # sans nom commun, seuls des codes non numériques peuvent servir de preuve
                    local = {normalize_key(v) for v in va} & {normalize_key(v) for v in vb}
                    if numeric or not local:
                        continue
                overlap = max(coverage(va, cb), coverage(vb, ca))
                if overlap < MIN_OVERLAP:
                    continue
                name_match = bool(shared)
                strong_values = overlap >= 0.9 and not numeric
                if not (name_match or strong_values):
                    continue
                confidence = round(0.6 * overlap + 0.4 * (1.0 if name_match else 0.0), 2)
                pair = (a.id, ca["container"], b.id, cb["container"])
                if pair in best and best[pair]["confidence"] >= confidence:
                    continue
                best[pair] = {
                    "entity": sorted(shared)[0] if shared else singular(ca["container"].lower()),
                    "left": {"source": a.id, "container": ca["container"], "key": ca["key"]},
                    "right": {"source": b.id, "container": cb["container"], "key": cb["key"]},
                    "status": "suggested",
                    "source": "auto",
                    "confidence": confidence,
                    "evidence": {
                        "overlap": round(overlap, 2),
                        "sampled_values": min(len(va), len(vb)),
                        "names_match": name_match,
                        "shared_words": sorted(shared),
                        "numeric_keys": numeric,
                    },
                }
    return sorted(best.values(), key=lambda m: -m["confidence"])


def _mapping_matches_docs(m: dict[str, Any], sources: dict[str, Source]) -> bool:
    for side in (m["left"], m["right"]):
        source = sources.get(side["source"])
        if not source:
            return False
        container = next((c for c in source.containers() if c.get("name") == side["container"]), None)
        if not container:
            return False
        names = {x.get("name") for x in (container.get("columns") or container.get("fields") or [])}
        if side["key"] not in names:
            return False
    return True


def refresh_mappings() -> list[dict[str, Any]]:
    """Recalcule les suggestions en conservant les choix de l'utilisateur
    (manuels, confirmés ou rejetés) tant qu'ils restent valides."""
    sources = {s.id: s for s in list_sources() if s.is_ready()}
    kept = [m for m in load_all_mappings()
            if (m.get("source") == "manual" or m.get("status") in ("confirmed", "rejected"))
            and _mapping_matches_docs(m, sources)]
    suggestions = [s for s in suggest_mappings(list(sources.values())) if not any(same_link(s, k) for k in kept)]
    mappings = kept + suggestions
    save_mappings(mappings)
    return mappings


def save_user_mappings(mappings: Any) -> list[dict[str, Any]]:
    """Remplace les correspondances par celles de l'utilisateur (après vérification
    contre la documentation des sources)."""
    if not isinstance(mappings, list):
        raise ValueError("Les correspondances doivent être une liste.")
    sources = {s.id: s for s in list_sources()}
    cleaned = []
    for index, m in enumerate(mappings, start=1):
        if not isinstance(m, dict) or not mapping_is_valid(m):
            raise ValueError(f"Correspondance {index} incomplète : left/right.source, container et key sont requis, "
                             "sur deux sources différentes.")
        if not _mapping_matches_docs(m, sources):
            raise ValueError(f"Correspondance {index} : source, table/collection ou colonne/champ introuvable.")
        normalize = m.get("normalize") or None
        if normalize is not None and normalize not in NORMALIZE_MODES:
            raise ValueError(f"Correspondance {index} : normalisation inconnue {normalize!r}.")
        status = m.get("status", "confirmed")
        if status not in ("confirmed", "suggested", "rejected"):
            raise ValueError(f"Correspondance {index} : statut invalide {status!r}.")
        cleaned.append({
            "entity": str(m.get("entity") or m["left"]["container"]),
            "left": {k: m["left"][k] for k in ("source", "container", "key")},
            "right": {k: m["right"][k] for k in ("source", "container", "key")},
            "status": status,
            "source": "manual" if m.get("source") != "auto" else "auto",
            **({"confidence": m["confidence"]} if "confidence" in m else {}),
            **({"evidence": m["evidence"]} if "evidence" in m else {}),
            **({"normalize": normalize} if normalize else {}),
        })
    save_mappings(cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# Démarrage : migration de l'ancien format, démo
# ---------------------------------------------------------------------------

def migrate_legacy() -> bool:
    """Ancien espace de travail (une SQLite + un MongoDB) -> registre de sources. Une seule fois."""
    if registry_exists():
        return False
    ids: dict[str, str] = {}
    if LEGACY_SQLITE_DB.exists():
        ids["sqlite"] = add_source("SQLite", "sqlite", {"path": "sqlite/data.db"}).id
    conn = load_json(LEGACY_MONGO_CONNECTION, {})
    if isinstance(conn, dict) and conn.get("uri") and conn.get("database"):
        ids["mongodb"] = add_source("MongoDB", "mongodb", {"uri": conn["uri"], "database": conn["database"]}).id
    elif LEGACY_MONGO_DATA.exists():
        ids["mongodb"] = add_source("MongoDB (export)", "mongodb", {"file": "mongodb/data.json"}).id
    if not ids:
        return False
    save_mappings(load_all_mappings(ids))
    analyze_workspace()
    return True


def bootstrap_demo(spec_path: str | None, wait_s: float = 120) -> None:
    """Enregistre les sources décrites dans `spec_path` (démo) si le registre est vide.
    Les serveurs peuvent encore démarrer : on réessaie l'analyse jusqu'à `wait_s` secondes."""
    if not spec_path or (registry_exists() and list_sources()):
        return
    spec_file = Path(spec_path)
    if not spec_file.exists():
        return
    bootstrap_state.update(running=True, message="Enregistrement des sources de démonstration…")
    try:
        spec = json.loads(spec_file.read_text(encoding="utf-8"))
        added = [add_source(s.get("name", s["id"]), s["kind"], s.get("config", {}), source_id=s["id"])
                 for s in spec.get("sources", [])]
        deadline = time.monotonic() + wait_s
        pending = list(added)
        while pending and time.monotonic() < deadline:
            for source in list(pending):
                try:
                    analyze_source(source)
                    pending.remove(source)
                except (DataSourceUnavailable, ValueError):
                    pass
            if pending:
                bootstrap_state["message"] = f"En attente de {', '.join(s.name for s in pending)}…"
                time.sleep(3)
        mappings_file = spec.get("mappings_file")
        if mappings_file:
            path = (spec_file.parent / mappings_file).resolve()
            try:
                save_user_mappings(load_json(path, {}).get("mappings", []))
            except ValueError as exc:
                bootstrap_state["message"] = f"Correspondances de démo ignorées : {exc}"
        refresh_mappings()
        reset_index()
        bootstrap_state["message"] = None if not pending else \
            f"Sources non analysées (injoignables) : {', '.join(s.name for s in pending)}. Utilisez « Réanalyser »."
    finally:
        bootstrap_state["running"] = False


def startup() -> None:
    """Migration éventuelle puis démo (en arrière-plan, pour ne pas bloquer le démarrage de l'API)."""
    def run() -> None:
        try:
            if not migrate_legacy():
                bootstrap_demo(os.getenv("DATATALK_BOOTSTRAP_SOURCES"))
        except Exception as exc:   # le démarrage de l'API ne doit jamais échouer pour autant
            bootstrap_state.update(running=False, message=f"Initialisation des sources impossible : {exc}")
    threading.Thread(target=run, name="datatalk-startup", daemon=True).start()
