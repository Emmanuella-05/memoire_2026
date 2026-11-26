"""Étape de COMBINAISON : calcul final sur les résultats réunis de plusieurs bases.

La chaîne d'étapes classique transmet des identifiants : elle sait FILTRER une base selon une autre, mais pas
réunir des VALEURS venant de bases différentes (« nombre de tickets SAV [MongoDB] par niveau de fidélité
[PostgreSQL] », « note moyenne [SQLite] par décennie de publication [PostgreSQL] »).

En mode combinaison (champ « combine » du plan) :
  1. chaque étape renvoie la clé de liaison ET ses valeurs (agents SQL / MongoDB, StepIO.keep_values) ;
  2. le CODE réunit les résultats en mémoire, étape par étape, sur les clés des correspondances confirmées
     (avec leur normalisation éventuelle) -> une table « donnees » ;
  3. le LLM écrit UNE requête SELECT (SQLite) sur cette table, qui fait le calcul final ;
  4. la requête s'exécute dans une base SQLite EN MÉMOIRE, créée pour l'occasion : aucun accès aux bases de
     l'utilisateur, autorisation limitée à la lecture, durée bornée. 3 tentatives, avec correction.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

from ..llm import claude_json
from ..tools.catalog_tools import get_path, normalize_for_join

MAX_COMBINED_ROWS = 200_000
MAX_RESULT_ROWS = 1000
MAX_ATTEMPTS = 3
TIMEOUT_S = 10.0

SYSTEM_PROMPT = """Tu es l'agent de calcul final de DataTalk.
Les résultats de plusieurs bases ont été réunis par le code dans UNE table SQLite nommée « donnees »
(une ligne par combinaison d'entités reliées). On te donne ses colonnes (avec leur base d'origine et des
exemples de valeurs), le calcul à faire et la question de l'utilisateur.
Écris UNE requête SQLite en lecture seule (SELECT ou WITH) sur la table donnees qui fait ce calcul
(regroupement, somme, moyenne, comptage, tri, filtre...) et répond à la question.
- N'utilise que la table donnees et ses colonnes, entre guillemets doubles si besoin.
- Attention aux doublons : une même entité peut apparaître sur plusieurs lignes après la réunion ;
  utilise COUNT(DISTINCT ...) quand il faut compter des entités.
- Les valeurs texte qui représentent des dates ou des nombres doivent être converties (CAST, substr, strftime).
- Une moyenne se calcule sur les valeurs d'origine : si la table contient une somme et un nombre par entité,
  la moyenne vaut SUM(somme) / SUM(nombre) ; ne fais jamais la moyenne de moyennes.
Réponds STRICTEMENT avec un JSON de la forme : {"sql": "<requête>"}"""


def _join_rows(specs: list[dict[str, Any]], results: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Réunit les lignes des étapes successives sur les clés de liaison (jointure interne, en mémoire).

    Une colonne déjà présente est renommée « e<n° d'étape>_<nom> » ; `origin` dit de quelle base vient chaque colonne."""
    origin: dict[str, str] = {}
    renamed: list[dict[str, str]] = []          # pour chaque étape : nom d'origine -> nom dans la table réunie
    combined: list[dict[str, Any]] = []
    per_step = []
    for i, (spec, res) in enumerate(zip(specs, results)):
        rows = res.get("results") or []
        per_step.append(len(rows))
        names: dict[str, str] = {}
        for c in dict.fromkeys(c for row in rows for c in row):
            names[c] = c if c not in origin else f"e{i + 1}_{c}"
            origin[names[c]] = spec["source"]
        renamed.append(names)
        if i == 0:
            combined = [{names[c]: v for c, v in row.items()} for row in rows]
            continue
        prev = specs[i - 1]
        mode = prev.get("normalize")
        out_col = renamed[i - 1].get(prev["out"]["key"], prev["out"]["key"])
        index: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            k = normalize_for_join(get_path(row, spec["in"]["key"]), mode)
            if k is not None:
                index.setdefault(k, []).append(row)
        merged: list[dict[str, Any]] = []
        for left in combined:
            for right in index.get(normalize_for_join(get_path(left, out_col), mode), []):
                merged.append({**left, **{names[c]: v for c, v in right.items()}})
                if len(merged) > MAX_COMBINED_ROWS:
                    raise ValueError(f"Plus de {MAX_COMBINED_ROWS} lignes après la réunion des résultats : "
                                     "précisez la question (filtre plus restrictif, valeurs agrégées par entité).")
        combined = merged
    return combined, {"origin": origin, "per_step_rows": per_step}


def _sql_value(v: Any) -> Any:
    if v is None or isinstance(v, (int, float, str)):
        return v
    if isinstance(v, bool):
        return int(v)
    return json.dumps(v, ensure_ascii=False, default=str)


def _load(rows: list[dict[str, Any]]) -> tuple[sqlite3.Connection, list[str]]:
    columns = list(dict.fromkeys(c for row in rows for c in row))
    conn = sqlite3.connect(":memory:")
    quoted = ", ".join('"' + c.replace('"', '""') + '"' for c in columns)
    conn.execute(f"CREATE TABLE donnees ({quoted})")
    marks = ", ".join("?" * len(columns))
    conn.executemany(f"INSERT INTO donnees VALUES ({marks})",
                     ([_sql_value(row.get(c)) for c in columns] for row in rows))
    # À partir d'ici : lecture seule (aucune écriture, aucun ATTACH, aucune autre base).
    allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}

    def authorizer(action: int, *_: Any) -> int:
        return sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY
    conn.set_authorizer(authorizer)
    return conn, columns


def _run(conn: sqlite3.Connection, sql: str) -> list[dict[str, Any]]:
    text = sql.strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", text) or ";" in text:
        raise ValueError("Une seule requête SELECT (ou WITH) est autorisée.")
    deadline = time.monotonic() + TIMEOUT_S
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cur = conn.execute(text)
        names = [d[0] for d in cur.description or []]
        rows = [dict(zip(names, r)) for r in cur.fetchmany(MAX_RESULT_ROWS + 1)]
    except sqlite3.OperationalError as exc:
        if "interrupted" in str(exc):
            raise ValueError(f"Calcul interrompu après {TIMEOUT_S:.0f} s.") from exc
        raise
    finally:
        conn.set_progress_handler(None, 0)
    return rows[:MAX_RESULT_ROWS]


def _describe(rows: list[dict[str, Any]], columns: list[str], origin: dict[str, str]) -> str:
    lines = []
    for c in columns:
        values = []
        for row in rows:
            v = row.get(c)
            if v is not None and v not in values:
                values.append(v)
            if len(values) == 3:
                break
        shown = ", ".join(json.dumps(_sql_value(v), ensure_ascii=False)[:60] for v in values)
        lines.append(f'- "{c}" (base {origin.get(c, "?")}) ex : {shown}')
    return "\n".join(lines)


def combine(question: str, plan: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any]:
    """Retourne {"rows", "status", "message", "stats", "trace"}."""
    specs = plan["steps"]
    instruction = plan.get("combine") or question
    try:
        rows, stats = _join_rows(specs, results)
    except ValueError as exc:
        return {"rows": [], "status": "error", "message": str(exc), "stats": None, "trace": {"instruction": instruction}}
    trace: dict[str, Any] = {"instruction": instruction, "combined_rows": len(rows),
                             "per_step_rows": stats["per_step_rows"]}
    if not rows:
        return {"rows": [], "status": "no_data", "stats": None, "trace": trace, "message": (
            "Les résultats des différentes bases n'ont aucune entité en commun après la réunion : rien à calculer.")}
    conn, columns = _load(rows)
    prompt = (f"Table donnees : {len(rows)} lignes, colonnes :\n{_describe(rows, columns, stats['origin'])}\n\n"
              f"Calcul à faire : {instruction}\n\nQuestion de l'utilisateur : {question}")
    current, issue, sql = prompt, None, None
    try:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                parsed = claude_json(current, system=SYSTEM_PROMPT, max_tokens=600)
                sql = parsed.get("sql") if isinstance(parsed, dict) else None
                if not isinstance(sql, str) or not sql.strip():
                    raise ValueError("champ « sql » absent")
                out = _run(conn, sql)
            except (ValueError, sqlite3.Error) as exc:
                issue = str(exc)
                current = (f"{prompt}\n\nTa requête précédente :\n{sql}\na échoué : {issue}\n"
                           "Corrige-la. Même format JSON.")
                continue
            trace.update(sql=sql.strip(), attempts=attempt, rows=len(out))
            if not out:
                return {"rows": [], "status": "no_data", "stats": None, "trace": trace,
                        "message": "Le calcul final sur les résultats réunis ne renvoie aucune ligne."}
            return {"rows": out, "status": "ok", "message": None, "stats": None, "trace": trace}
    finally:
        conn.close()
    trace.update(sql=sql, attempts=MAX_ATTEMPTS, error=issue)
    return {"rows": [], "status": "error", "stats": None, "trace": trace,
            "message": f"Calcul final sur les résultats réunis : échec après {MAX_ATTEMPTS} tentatives : {issue}"}
