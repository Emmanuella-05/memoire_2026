"""Outils du plan multi-bases : une chaîne d'étapes dépendantes.

Chaque étape (sauf la dernière) répond à sa sous-question et retourne les identifiants
(clé de la correspondance avec l'étape suivante) des entités concernées. Ces identifiants
sont INJECTÉS PAR LE CODE dans la requête de l'étape suivante, jamais recopiés par un LLM :
  - SQL     : CTE `selected_ids(id)` placée devant la requête du modèle (syntaxe du dialecte) ;
  - MongoDB : étape `{"$match": {<clé>: {"$in": [...]}}}` placée en tête du pipeline.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
import re
from typing import Any

from ..sources.registry import Source
from .catalog_tools import get_path, normalize_key

MAX_JOIN_KEYS = int(os.getenv("DATATALK_MAX_JOIN_KEYS", "50000"))   # VALUES / $in : testé avec 40 200 identifiants (SQLite -> MongoDB)
DISPLAY_KEYS = 20  # nombre d'identifiants affichés dans la requête montrée à l'utilisateur


def extract_keys(rows: list[dict[str, Any]], key: str) -> list[Any]:
    """Valeurs distinctes (ordre conservé) de la clé de jointure dans les résultats d'une étape."""
    seen: set[str] = set()
    keys: list[Any] = []
    for row in rows:
        value = get_path(row, key)
        norm = normalize_key(value)
        if norm is None or norm in seen:
            continue
        seen.add(norm)
        keys.append(value)
    return keys


def _declared_type(source: Source, container: str, name: str) -> str:
    """Type documenté d'une colonne (SQL) ou d'un champ (MongoDB) d'une source."""
    for c in source.containers():
        if c.get("name") == container:
            for f in (c.get("columns") or c.get("fields") or []):
                if f.get("name") == name:
                    return str(f.get("type") or "")
    return ""


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        return int(value)
    return None


def coerce_for_sql(keys: list[Any], source: Source, table: str, column: str) -> list[Any]:
    """Aligne le type des identifiants sur celui de la colonne SQL (INTEGER, TEXT, VARCHAR...)."""
    declared = _declared_type(source, table, column).upper()
    out: list[Any] = []
    for key in keys:
        if "INT" in declared:
            number = _as_int(key)
            out.append(number if number is not None else str(key))
        elif any(t in declared for t in ("REAL", "FLOA", "DOUB", "NUM", "DEC")):
            try:
                out.append(float(key))
            except (TypeError, ValueError):
                out.append(str(key))
        elif declared:
            out.append(str(key))
        else:
            out.append(key if isinstance(key, (int, float)) else str(key))
    return out


def coerce_for_mongo(keys: list[Any], source: Source, collection: str, field: str) -> list[Any]:
    """Aligne le type des identifiants sur celui du champ MongoDB. Type inconnu ou
    mixte : on fournit les deux formes (nombre et texte), ce qui est sans risque pour $in."""
    declared = _declared_type(source, collection, field).lower()
    out: list[Any] = []
    for key in keys:
        number = _as_int(key)
        if declared in ("integer", "int", "number", "float", "long"):
            out.append(number if number is not None else key)
        elif declared in ("string", "text"):
            out.append(str(key))
        elif declared == "objectid":
            out.append({"$oid": str(key)})
        else:
            out.append(key)
            alt = (number if number is not None else None) if isinstance(key, str) else str(key)
            if alt is not None and alt != key:
                out.append(alt)
    return out


# --- Étape 1 : identifiants dédoublonnés par le code, pas par le modèle ----------------------------------

DEDUP_NOTE = ("(Note : les doublons sont éliminés automatiquement ensuite ; ne pas exiger de DISTINCT ni de "
              "$group pour dédoublonner.)")


def distinct_keys_pipeline(pipeline: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Ajoute au pipeline le dédoublonnage de la clé transmise ($group puis $project). Toujours appliqué :
    sur un pipeline qui a déjà regroupé par cette clé, ces deux étapes ne changent rien au résultat."""
    return list(pipeline) + [{"$group": {"_id": f"${key}"}}, {"$project": {key: "$_id", "_id": 0}}]


def distinct_keys_sql(sql: str, key: str) -> str:
    """Enveloppe une requête qui n'a ni DISTINCT ni GROUP BY pour ne garder que les valeurs distinctes de la clé."""
    sql = sql.strip().rstrip(";").strip()
    if re.search(r"\bDISTINCT\b|\bGROUP\s+BY\b", sql, re.IGNORECASE):
        return sql
    column = key if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) else '"' + key.replace('"', '""') + '"'
    return f"SELECT DISTINCT {column} FROM ({sql}) AS step_rows"     # alias exigé par PostgreSQL et MySQL


# --- SQL ---------------------------------------------------------------------

_WITH_RE = re.compile(r"^\s*WITH\s+(RECURSIVE\s+)?", re.IGNORECASE)


def with_selected_ids(sql: str, ids_cte: str) -> str:
    """Place devant `sql` la CTE selected_ids(id) (écrite par l'adaptateur, dans son dialecte)."""
    sql = sql.strip().rstrip(";").strip()
    match = _WITH_RE.match(sql)
    if match:   # la requête a déjà ses propres CTE : on ajoute la nôtre en tête
        return f"WITH {match.group(1) or ''}{ids_cte}, {sql[match.end():]}"
    return f"WITH {ids_cte} {sql}"


def display_sql(sql: str, keys: list[Any]) -> str:
    """Requête montrée à l'utilisateur : celle du modèle, précédée de la provenance des identifiants."""
    shown = ", ".join(str(k) for k in keys[:DISPLAY_KEYS])
    more = f", … (+{len(keys) - DISPLAY_KEYS})" if len(keys) > DISPLAY_KEYS else ""
    return f"-- selected_ids = {len(keys)} identifiant(s) transmis par l'étape précédente : {shown}{more}\n{sql.strip()}"


# --- MongoDB -----------------------------------------------------------------

def with_selected_keys(pipeline: list[dict[str, Any]], key: str, keys: list[Any]) -> list[dict[str, Any]]:
    return [{"$match": {key: {"$in": keys}}}] + list(pipeline)


def display_pipeline(pipeline: list[dict[str, Any]], keys: list[Any]) -> list[dict[str, Any]]:
    """Pipeline montré à l'utilisateur : la liste d'identifiants est abrégée si elle est longue."""
    if len(keys) <= DISPLAY_KEYS * 2 or not pipeline:
        return pipeline
    stage = pipeline[0]
    (field, cond), = stage["$match"].items()
    short = list(cond["$in"][:DISPLAY_KEYS]) + [f"… (+{len(cond['$in']) - DISPLAY_KEYS} identifiants)"]
    return [{"$match": {field: {"$in": short}}}] + pipeline[1:]


# --- Entrées / sorties d'une étape -------------------------------------------

_TOP_N = re.compile(r"\b(top|premi[eè]re?s?|derni[eè]re?s?|meilleure?s?|pire?s?|plus\s+\w+\s+\d+|\d+\s+(premi|derni|meilleur|plus))",
                    re.IGNORECASE)


def limit_issue(query_text: str, question: str, mongo: bool = False) -> str | None:
    """Étape qui transmet ses résultats : un LIMIT ($limit) écrit par le modèle tronquerait les données en silence
    (défaut trouvé par l'évaluation : « LIMIT 20000 » sur 40 200 expéditions). Refusé, sauf « top N » demandé."""
    pattern = r'"\$limit"\s*:' if mongo else r"\bLIMIT\s+\d+"
    if re.search(pattern, query_text or "", re.IGNORECASE) and not _TOP_N.search(question or ""):
        what = "$limit" if mongo else "LIMIT"
        return (f"Retire le {what} : cette étape transmet ses résultats à la suite de la chaîne et TOUTES les lignes "
                "sont nécessaires (la question ne demande pas un « top N »).")
    return None


@dataclass
class StepIO:
    """Ce qu'une étape reçoit et ce qu'elle doit transmettre.

    in_container / in_key : table (ou collection) et clé sur lesquelles filtrer les identifiants
                            reçus de l'étape précédente (`keys`) ; absent pour la première étape.
    out_container / out_key : table (ou collection) et clé dont l'étape doit renvoyer les valeurs
                              à l'étape suivante ; absent pour la dernière étape."""
    in_container: str | None = None
    in_key: str | None = None
    keys: list[Any] = field(default_factory=list)
    out_container: str | None = None
    out_key: str | None = None
    # Mode combinaison : l'étape renvoie la clé ET les valeurs utiles au calcul final (pas seulement les
    # identifiants) ; les lignes sont gardées telles quelles et réunies en mémoire après la dernière étape.
    keep_values: bool = False

    @property
    def receives(self) -> bool:
        return bool(self.in_key)

    @property
    def sends(self) -> bool:
        return bool(self.out_key)
