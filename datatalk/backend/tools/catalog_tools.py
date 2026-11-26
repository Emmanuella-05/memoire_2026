"""Helpers de catalogue partagés par les agents, l'ingestion et le RAG.

Chemins de l'espace de travail, écriture JSON atomique, correspondances entre
sources (format multi-bases), utilitaires de clés et fusion en mémoire.

Les sources de données elles-mêmes (SQLite, PostgreSQL, MySQL, MongoDB) sont
décrites dans backend/sources/ (registre + adaptateurs).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any


DATA_DIR = Path(os.getenv("DATATALK_DATA_DIR", Path(__file__).resolve().parents[2] / "data")).resolve()
MAPPINGS_FILE = DATA_DIR / "mappings.json"
BUSINESS_RULES_FILE = DATA_DIR / "business_rules.json"

# Anciens emplacements (une SQLite + un MongoDB) : lus une seule fois, par la migration
# automatique vers le registre de sources (backend/sources/registry.py).
LEGACY_SQLITE_DB = DATA_DIR / "sqlite" / "data.db"
LEGACY_MONGO_DATA = DATA_DIR / "mongodb" / "data.json"
LEGACY_MONGO_CONNECTION = DATA_DIR / "mongodb" / "connection.json"


class DataSourceUnavailable(RuntimeError):
    """Une source de données n'est pas utilisable (base absente, serveur
    injoignable...). Ce n'est pas une requête à corriger : les agents laissent
    remonter l'erreur au lieu de relancer le LLM."""


def _write_json(path: Path, payload: Any) -> Path:
    """Écriture atomique : fichier temporaire puis remplacement, pour ne jamais
    laisser un JSON tronqué si le processus s'arrête en cours d'écriture."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return path


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default if default is not None else {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default if default is not None else {}


# ---------------------------------------------------------------------------
# URI : masquage des identifiants
# ---------------------------------------------------------------------------

def uri_has_credentials(uri: str) -> bool:
    return bool(re.match(r"^[a-z][a-z0-9+.\-]*://[^/@]*@", uri.strip(), re.IGNORECASE))


def mask_uri(uri: str) -> str:
    """URI sans mot de passe (affichable) : postgresql://bob:***@hôte/base."""
    return re.sub(r"^([a-z][a-z0-9+.\-]*://)([^/:@]*)(:[^/@]*)?@", lambda m: f"{m.group(1)}{m.group(2)}"
                  + (":***" if m.group(3) else "") + "@", uri.strip(), flags=re.IGNORECASE)


# ---------------------------------------------------------------------------
# Correspondances entre deux sources
# ---------------------------------------------------------------------------
# Format : {"entity", "left": {"source", "container", "key"}, "right": {...},
#           "status": "suggested" | "confirmed" | "rejected", "source": "auto" | "manual",
#           "confidence", "evidence"}
# `container` est une table (SQL) ou une collection (MongoDB).
#
# Règle : la détection automatique ne fait que PROPOSER. Seule une correspondance confirmée
# par l'utilisateur (ou saisie à la main) est utilisée pour relier deux bases : une jointure
# fausse donnerait une réponse fausse sans aucun message d'erreur.

def _side(mapping: dict[str, Any], name: str) -> dict[str, Any]:
    side = mapping.get(name)
    return side if isinstance(side, dict) else {}


def mapping_is_valid(mapping: dict[str, Any]) -> bool:
    left, right = _side(mapping, "left"), _side(mapping, "right")
    return bool(all(left.get(k) for k in ("source", "container", "key"))
                and all(right.get(k) for k in ("source", "container", "key"))
                and left["source"] != right["source"])


def mapping_is_trusted(mapping: dict[str, Any]) -> bool:
    """Utilisable pour relier deux bases : valide ET confirmée (ou saisie) par l'utilisateur."""
    if not mapping_is_valid(mapping) or mapping.get("status") == "rejected":
        return False
    return mapping.get("status") == "confirmed" or mapping.get("source") == "manual"


def same_link(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Même relation, quel que soit le sens (gauche/droite)."""
    def ends(m: dict[str, Any]) -> frozenset[tuple[str, str, str]]:
        return frozenset((s["source"], s["container"], s["key"]) for s in (_side(m, "left"), _side(m, "right")))
    return ends(a) == ends(b)


def _migrate_mapping(m: dict[str, Any], legacy_ids: dict[str, str]) -> dict[str, Any] | None:
    """Ancien format {"sqlite": {table, key}, "mongodb": {collection, key}} -> nouveau format."""
    if "left" in m:
        return m
    sql, mongo = m.get("sqlite") or {}, m.get("mongodb") or {}
    if not (sql.get("table") and sql.get("key") and mongo.get("collection") and mongo.get("key")):
        return None
    if not (legacy_ids.get("sqlite") and legacy_ids.get("mongodb")):
        return None
    out = {k: v for k, v in m.items() if k not in ("sqlite", "mongodb")}
    out["left"] = {"source": legacy_ids["sqlite"], "container": sql["table"], "key": sql["key"]}
    out["right"] = {"source": legacy_ids["mongodb"], "container": mongo["collection"], "key": mongo["key"]}
    return out


def load_all_mappings(legacy_ids: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Toutes les correspondances du fichier, y compris celles rejetées."""
    payload = load_json(MAPPINGS_FILE, {"mappings": []})
    if isinstance(payload, dict):
        payload = payload.get("mappings", [])
    if not isinstance(payload, list):
        return []
    out = []
    for m in payload:
        if isinstance(m, dict):
            migrated = _migrate_mapping(m, legacy_ids or {})
            if migrated:
                out.append(migrated)
    return out


def save_mappings(mappings: list[dict[str, Any]]) -> None:
    _write_json(MAPPINGS_FILE, {"mappings": mappings})


def load_mappings() -> list[dict[str, Any]]:
    """Correspondances utilisables pour relier deux bases (confirmées ou saisies)."""
    return [m for m in load_all_mappings() if mapping_is_trusted(m)]


# Normalisation des valeurs de clé, choisie par l'utilisateur quand la même entité est écrite différemment
# dans deux bases (ex. « bookid_12 » ↔ « purchaseid_12 », « Plage-du-Midi » ↔ « plage du midi »).
# Jamais proposée automatiquement : rapprocher des valeurs de formats différents est une décision humaine.
NORMALIZE_MODES = {
    "digits": "chiffres seulement (bookid_12 = purchaseid_12)",
    "text": "texte sans casse, accents ni ponctuation (Plage-du-Midi = plage du midi)",
}


def normalize_for_join(value: Any, mode: str | None) -> str | None:
    """Forme comparable d'une valeur de clé selon le mode de normalisation de la correspondance."""
    key = normalize_key(value)
    if key is None or not mode:
        return key
    if mode == "digits":
        digits = re.sub(r"\D", "", key)
        return (digits.lstrip("0") or "0") if digits else None
    if mode == "text":
        import unicodedata
        plain = unicodedata.normalize("NFKD", key).encode("ascii", "ignore").decode().lower()
        plain = re.sub(r"[^a-z0-9]+", " ", plain).strip()
        return plain or None
    return key


def describe_mapping(m: dict[str, Any]) -> str:
    left, right = _side(m, "left"), _side(m, "right")
    norm = m.get("normalize")
    return (f"{m.get('entity') or '?'} : {left.get('source')}.{left.get('container')}({left.get('key')}) "
            f"↔ {right.get('source')}.{right.get('container')}({right.get('key')})"
            + (f" [valeurs rapprochées : {NORMALIZE_MODES[norm]}]" if norm in NORMALIZE_MODES else ""))


# ---------------------------------------------------------------------------
# Clés et fusion en mémoire
# ---------------------------------------------------------------------------

def get_path(row: dict[str, Any], path: str) -> Any:
    """Lit une valeur, avec support des chemins pointés (ex. 'customer.id')."""
    if path in row:
        return row[path]
    current: Any = row
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            return None
    return current


def normalize_key(value: Any) -> str | None:
    """Forme canonique d'une valeur de clé pour comparer deux bases :
    1, 1.0 et '1' désignent la même clé ; espaces ignorés ; None/listes/objets
    ne sont pas joignables."""
    if value is None or isinstance(value, (list, dict, set, tuple)):
        return None
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    text = str(value).strip()
    return text or None


def merge_results(
    left: list[dict[str, Any]],
    right: list[dict[str, Any]],
    left_key: str,
    right_key: str,
    how: str = "inner",
    right_prefix: str = "r_",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Jointure en mémoire entre les résultats de deux étapes (left, right).

    - 'inner' : seules les lignes présentes des deux côtés (défaut)
    - 'left'  : toutes les lignes de gauche, complétées quand elles existent
    Les relations un-à-plusieurs produisent une ligne par couple (aucune
    ligne n'est écrasée). Les champs de droite qui entrent en collision avec un
    champ de gauche sont préfixés par `right_prefix`.

    Retourne (lignes, statistiques) ; les statistiques permettent d'expliquer
    et de diagnostiquer la jointure (clés sans correspondance, doublons...).
    """
    if how not in ("inner", "left"):
        raise ValueError(f"Type de jointure inconnu : {how!r}")

    index: dict[str, list[dict[str, Any]]] = {}
    right_without_key = 0
    for row in right:
        key = normalize_key(get_path(row, right_key))
        if key is None:
            right_without_key += 1
            continue
        index.setdefault(key, []).append(row)

    merged: list[dict[str, Any]] = []
    matched_left = 0
    left_without_key = 0
    left_keys: set[str] = set()
    for left_row in left:
        key = normalize_key(get_path(left_row, left_key))
        if key is None:
            left_without_key += 1
            continue
        left_keys.add(key)
        matches = index.get(key, [])
        if not matches:
            if how == "left":
                merged.append(dict(left_row))
            continue
        matched_left += 1
        for right_row in matches:
            out = dict(left_row)
            for name, value in right_row.items():
                if name == right_key and right_key == left_key:
                    continue  # même colonne de jointure des deux côtés
                out[f"{right_prefix}{name}" if name in left_row else name] = value
            merged.append(out)

    unmatched_right = sum(len(rows) for key, rows in index.items() if key not in left_keys)
    stats = {
        "how": how,
        "left_rows": len(left),
        "right_rows": len(right),
        "joined_rows": len(merged),
        "matched_left_rows": matched_left,
        "unmatched_left_rows": len(left) - matched_left - left_without_key,
        "unmatched_right_rows": unmatched_right,
        "left_rows_without_key": left_without_key,
        "right_rows_without_key": right_without_key,
        "one_to_many": any(len(rows) > 1 for rows in index.values()),
    }
    return merged, stats


# ---------------------------------------------------------------------------
# Règles métier
# ---------------------------------------------------------------------------

def save_business_rules(content: bytes, filename: str = "business_rules.txt") -> Path:
    """Store optional business rules in a RAG-friendly canonical JSON format."""
    suffix = Path(filename).suffix.lower()
    try:
        text = content.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise ValueError("Les règles métier doivent être un fichier texte UTF-8.") from exc
    if not text:
        raise ValueError("Le fichier de règles métier est vide.")
    if suffix == ".json":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON de règles métier invalide : {exc}") from exc
        if isinstance(payload, dict):
            rules = payload.get("rules", [payload])
        elif isinstance(payload, list):
            rules = payload
        else:
            raise ValueError("Le JSON de règles métier doit contenir un objet ou une liste.")
    else:
        rules = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    if not rules:
        raise ValueError("Aucune règle métier trouvée dans le fichier.")
    _write_json(BUSINESS_RULES_FILE, {"rules": rules})
    return BUSINESS_RULES_FILE
