"""Agent SQL, à part entière, pour UNE source SQL (SQLite, PostgreSQL ou MySQL) :
il connaît le schéma et le dialecte de la source, génère la requête, la VALIDE
avant de l'exécuter, l'exécute, et se corrige en cas de rejet ou d'erreur.

Qui écrit la requête :
  - LLM_BASE_URL définie  -> modèles OUVERTS : SQLCoder (prompt brut, schéma en CREATE TABLE,
    question traduite en anglais) pour la tentative 1 ; un modèle chat ouvert pour les corrections
    (DATATALK_FIX_WITH=claude pour corriger avec le modèle principal) ;
  - sinon                 -> le modèle principal (Claude ou Ollama, voir llm.py).
Dans tous les cas, la validation sémantique reste faite par le modèle principal et les contrôles
déterministes (lecture seule, compilation par la base) restent identiques.

Pipeline par tentative (3 au maximum) :
  1. génération (ou correction de la tentative précédente)
  2. validation déterministe : lecture seule (tools.sql_tools.sql_rejection_reason)
     puis compilation par la base elle-même (EXPLAIN : tables/colonnes inconnues, syntaxe du dialecte)
  3. validation sémantique : le LLM vérifie que la requête répond à la question
  4. exécution, seulement si les validations passent

Étape d'une chaîne multi-bases (voir tools/hybrid_tools.StepIO) :
  - l'étape REÇOIT des identifiants : le code place la CTE selected_ids(id) devant la requête ;
  - l'étape TRANSMET des identifiants : la requête doit renvoyer la clé, dédoublonnée par le code.

Gestion d'erreurs : une requête mal formée ou rejetée est une « tentative
ratée » (on corrige). Une infrastructure indisponible (LLM, base injoignable) n'est
pas corrigible : l'exception remonte (LLMError / DataSourceUnavailable).
"""

from __future__ import annotations

import re
from typing import Any

from ..llm import LLMError, claude_json, fix_with_open_models, open_chat, open_complete, open_models_enabled
from ..sources.adapters import SQLAdapter, get_adapter
from ..sources.registry import Source
from ..tools.catalog_tools import DataSourceUnavailable
from ..tools.hybrid_tools import DEDUP_NOTE, MAX_JOIN_KEYS, StepIO, limit_issue, coerce_for_sql, display_sql, distinct_keys_sql, with_selected_ids
from ..tools.rag_tools import context as rag_context
from ..tools.schema_tools import schema_summary
from ..tools.translate_tools import to_english, translate_context_enabled

MAX_ATTEMPTS = 3
_INFRA_ERRORS = (LLMError, DataSourceUnavailable)

GENERATE_SYSTEM_PROMPT = """Tu es l'agent SQL de DataTalk.
Tu reçois le schéma des tables d'UNE base SQL (son dialecte est indiqué), du contexte
documentaire optionnel et une question en langage naturel. Tu dois produire UNE requête
SQL en lecture seule (SELECT ou WITH), écrite dans le dialecte de cette base, qui répond
à la question.
- N'utilise que les tables et colonnes du schéma, avec leur nom exact.
- Une colonne de type texte peut contenir des dates, des nombres ou des listes écrits en
  texte : déduis leur format des exemples de valeurs du schéma et convertis-les
  explicitement (CAST, fonctions de date du dialecte) avant de calculer ou de comparer.

Réponds STRICTEMENT avec un JSON de la forme :
{"sql": "<requête SQL>"}
Aucun texte, aucune explication, aucun bloc markdown hors de ce JSON."""

VALIDATE_SYSTEM_PROMPT = """Tu es le validateur SQL de DataTalk.
On te donne le schéma des tables d'une base SQL (son dialecte est indiqué), une question,
et une requête SQL générée pour y répondre. Vérifie que :
- la requête répond effectivement à la question posée
- les comparaisons/filtres sont cohérents avec le type de chaque colonne
  (ex: pas de comparaison numérique sur une colonne texte, format de date
  correct pour une colonne date)
- les agrégations et jointures ont un sens métier
La syntaxe a déjà été vérifiée par la base elle-même : ne la juge pas.

Réponds STRICTEMENT avec un JSON de la forme :
{"valid": true} ou {"valid": false, "issues": "<explication courte>"}
Aucun texte hors de ce JSON."""

FIX_PROMPT_TEMPLATE = """Base : {header}
{dialect}

Schéma :
{schema}

Question: {question}

La requête SQL suivante a été rejetée :
{sql}

Raison :
{issue}
{requirement}
Corrige la requête. Réponds STRICTEMENT avec le même format JSON :
{{"sql": "<requête corrigée>"}}"""

SELECTED_IDS_NOTE = (
    "(Note : la table temporaire selected_ids(id) contient déjà les identifiants sélectionnés "
    "par l'étape précédente.)"
)


def _header(source: Source, adapter: SQLAdapter) -> str:
    return f"{source.name} ({adapter.dialect_name})"


def _requirement(io: StepIO | None) -> str:
    """Consignes propres à une étape d'une chaîne multi-bases."""
    if not io:
        return ""
    parts = []
    if io.receives:
        parts.append(
            "Les identifiants déjà sélectionnés par l'étape précédente sont dans la table temporaire "
            f"selected_ids(id). Restreins-toi à eux, par exemple WHERE {io.in_container}.{io.in_key} IN "
            "(SELECT id FROM selected_ids). N'écris aucun identifiant toi-même et ne crée pas selected_ids."
        )
    if io.keep_values:
        keys = [k for k in (io.out_key, io.in_key) if k]
        parts.append(
            "Mode combinaison : les résultats de cette étape seront réunis avec ceux des autres bases par le code, "
            f"qui fera ensuite le calcul final. Retourne la ou les colonnes de liaison ({', '.join(repr(k) for k in keys)}) "
            "ET les colonnes de valeurs demandées par la sous-question, avec des noms explicites. Si la sous-question "
            "demande une valeur par entité (nombre, somme, moyenne), fais GROUP BY sur la colonne de liaison. Pour une moyenne, renvoie la somme et le nombre par entité, pas la moyenne. "
            "Ne fais pas le calcul final de la question et n'ajoute jamais de LIMIT."
        )
    elif io.sends:
        parts.append(
            f"Cette étape alimente l'étape suivante : retourne la colonne '{io.out_key}' (table "
            f"{io.out_container}) des lignes qui répondent à la question. Les doublons sont éliminés "
            "automatiquement : n'ajoute pas de DISTINCT pour dédoublonner. N'ajoute jamais de LIMIT (sauf si la "
            "question demande explicitement un « top N ») : TOUTES les lignes doivent être transmises. Si la condition "
            "porte sur un calcul par entité (moyenne, somme, nombre), utilise GROUP BY sur cette colonne avec HAVING."
        )
    return "\n\n" + "\n".join(parts) if parts else ""


# --- Modèles ouverts : SQLCoder ---------------------------------------------------------------------

# Prompt de la fiche de defog/sqlcoder-7b-2 ; la section « Instructions » reçoit le dialecte, les règles
# métier du RAG et les contraintes de l'étape. Décodage conseillé : sans échantillonnage, num_beams=4.
SQLCODER_TEMPLATE = """### Task
Generate a SQL query to answer [QUESTION]{question}[/QUESTION]

### Instructions
{instructions}

### Database Schema
The query will run on a database with the following schema:
{schema}

### Answer
Given the database schema, here is the SQL query that answers [QUESTION]{question}[/QUESTION]
[SQL]
"""

OPEN_FIX_SYSTEM_PROMPT = """You are an expert {dialect} engineer. You fix a failing SQL query.
Rules: the database is {dialect}; only use tables and columns that exist in the schema; the query must be a single
read-only SELECT (or WITH ... SELECT); use the possible values listed in the schema exactly as written.
Reply with ONLY the corrected query inside one ```sql code block."""

OPEN_FIX_PROMPT_TEMPLATE = """Database schema:
{schema}

Instructions:
{instructions}

Question: {question}

This SQL query was rejected:
{sql}

Reason:
{issue}

Write the corrected query."""


def _quote_ident(name: str) -> str:
    return name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) else '"' + name.replace('"', '""') + '"'


def _schema_ddl(source: Source, io: StepIO | None = None) -> str:
    """Schéma en CREATE TABLE (le format que SQLCoder connaît), avec clés primaires et étrangères pour
    guider les jointures, et les valeurs possibles des colonnes catégorielles en commentaire."""
    tables = source.containers()
    statements = []
    for table in tables:
        entries: list[tuple[str, str | None]] = []
        pks = []
        for col in table.get("columns", []):
            name = _quote_ident(str(col.get("name", "")))
            values = col.get("distinct_values")
            comment = ("possible values: " + ", ".join("'" + str(v).replace("'", "''") + "'" for v in values)) if values else None
            entries.append((f"{name} {col.get('type') or 'TEXT'}", comment))
            if col.get("primary_key"):
                pks.append(name)
        if pks:
            entries.append((f"PRIMARY KEY ({', '.join(pks)})", None))
        for fk in table.get("foreign_keys", []):
            entries.append((
                f"FOREIGN KEY ({_quote_ident(str(fk.get('column', '')))}) "
                f"REFERENCES {_quote_ident(str(fk.get('references_table', '')))}"
                f"({_quote_ident(str(fk.get('references_column', '')))})", None))
        body = "\n".join(
            "  " + text + ("," if i < len(entries) - 1 else "") + (f" -- {comment}" if comment else "")
            for i, (text, comment) in enumerate(entries)
        )
        statements.append(f"CREATE TABLE {_quote_ident(str(table.get('name', '')))} (\n{body}\n);")
    if io and io.receives:
        key_type = next((c.get("type") for t in tables if t.get("name") == io.in_container
                         for c in t.get("columns", []) if c.get("name") == io.in_key), None) or "INTEGER"
        statements.append(f"CREATE TABLE selected_ids (id {key_type}); -- identifiers already selected by the previous step")
    return "\n\n".join(statements) if statements else "-- no table documented"


def _open_requirement(io: StepIO | None) -> list[str]:
    if not io:
        return []
    lines = []
    if io.receives:
        lines.append(f"- Table selected_ids(id) holds the identifiers already selected by the previous step: restrict to "
                     f"them, e.g. WHERE {io.in_container}.{io.in_key} IN (SELECT id FROM selected_ids). Never write "
                     "identifiers yourself")
    if io.sends:
        lines.append(f"- This step feeds the next one: return column {io.out_container}.{io.out_key} of the rows that "
                     "answer the question; duplicates are removed automatically, so do not add DISTINCT just for that. "
                     "Never add LIMIT (unless the question explicitly asks for a top N): ALL rows must be passed on. "
                     f"If the condition depends on a per-entity computation (average, sum, count), GROUP BY "
                     f"{io.out_key} with HAVING")
    return lines


def _open_instructions(source: Source, adapter: SQLAdapter, question: str, io: StepIO | None) -> str:
    lines = [
        "- If you cannot answer the question with the available database schema, return 'I do not know'",
        f"- {adapter.dialect_rules('en')}",
        "- Only use the tables and columns of the schema below; never invent one",
        "- For text columns with listed possible values, use those values exactly as written",
        "- Write a single read-only SELECT query",
    ] + _open_requirement(io)
    ctx = rag_context(question, database=source.id)     # règles métier : récupérées avec la question d'origine
    if ctx.strip():
        if translate_context_enabled():
            ctx = to_english(ctx)
        lines += [f"- {line.strip()}" for line in ctx.splitlines() if line.strip()]
    return "\n".join(lines)


def extract_sql(raw: str) -> str:
    """Isole la requête SQL de la sortie brute d'un modèle (bloc markdown, marqueur [SQL], texte après
    le « ; »). Lève ValueError si ce n'est pas un SELECT."""
    text = raw.strip()
    fence = re.search(r"```(?:sql|sqlite|postgresql|mysql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    text = fence.group(1).strip() if fence else re.sub(r"^\s*```(?:sql)?", "", text, flags=re.IGNORECASE).strip()
    text = re.sub(r"^\s*(\[SQL\]|SQL\s*:)\s*", "", text, flags=re.IGNORECASE).strip()
    if re.match(r"^'?I do not know'?", text, re.IGNORECASE):
        raise ValueError("Le modèle indique qu'il ne peut pas répondre avec ce schéma.")
    quote = None
    for i, ch in enumerate(text):          # coupe au premier « ; » hors chaîne
        if quote:
            if ch == quote:
                quote = None
        elif ch in ("'", '"'):
            quote = ch
        elif ch == ";":
            text = text[:i]
            break
    text = text.strip()
    if not re.match(r"^(SELECT|WITH)\b", text, re.IGNORECASE):
        raise ValueError(f"Le modèle n'a pas produit de requête SELECT : {raw[:120]!r}")
    return text


# --- Génération / correction / validation ------------------------------------------------------------

def generate_sql(source: Source, adapter: SQLAdapter, question: str, io: StepIO | None = None) -> str:
    if open_models_enabled():
        prompt = SQLCODER_TEMPLATE.format(
            question=to_english(question), instructions=_open_instructions(source, adapter, question, io),
            schema=_schema_ddl(source, io),
        )
        return extract_sql(open_complete(prompt, role="sql", max_tokens=400, num_beams=4))
    prompt = (
        f"Base : {_header(source, adapter)}\n{adapter.dialect_rules()}\n\n"
        f"Schéma :\n{schema_summary(source)}\n\n"
        f"Contexte documentaire:\n{rag_context(question, database=source.id)}\n\n"
        f"Question: {question}{_requirement(io)}"
    )
    return _read_sql(claude_json(prompt, system=GENERATE_SYSTEM_PROMPT, max_tokens=500))


def fix_sql(source: Source, adapter: SQLAdapter, question: str, sql: str, issue: str,
            io: StepIO | None = None) -> str:
    if fix_with_open_models():
        prompt = OPEN_FIX_PROMPT_TEMPLATE.format(
            schema=_schema_ddl(source, io), instructions=_open_instructions(source, adapter, question, io),
            question=to_english(question), sql=sql, issue=issue,
        )
        system = OPEN_FIX_SYSTEM_PROMPT.format(dialect=adapter.dialect_name)
        return extract_sql(open_chat(prompt, system=system, role="general", max_tokens=400))
    prompt = FIX_PROMPT_TEMPLATE.format(
        header=_header(source, adapter), dialect=adapter.dialect_rules(), schema=schema_summary(source),
        question=question, sql=sql, issue=issue, requirement=_requirement(io),
    )
    return _read_sql(claude_json(prompt, system=GENERATE_SYSTEM_PROMPT, max_tokens=500))


def _read_sql(parsed: dict[str, Any]) -> str:
    sql = parsed.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("La réponse du modèle ne contient pas de champ 'sql' exploitable.")
    return sql.strip()


def validate_sql(source: Source, adapter: SQLAdapter, question: str, sql: str,
                 executable: str | None = None, notes: list[str] | None = None) -> dict[str, Any]:
    """Validation en trois temps : textuelle (lecture seule), compilation par la base,
    puis sémantique (LLM). `executable` est la requête réellement exécutée (avec la CTE
    selected_ids et/ou le dédoublonnage) quand elle diffère de celle écrite par le modèle."""
    reason = adapter.check(executable or sql)
    if reason:
        return {"valid": False, "issues": reason}

    note_text = "".join(f"\n{n}" for n in (notes or []))
    prompt = (f"Base : {_header(source, adapter)}\n\nSchéma :\n{schema_summary(source)}\n\n"
              f"Question: {question}{note_text}\n\nRequête: {sql}")
    try:
        parsed = claude_json(prompt, system=VALIDATE_SYSTEM_PROMPT, max_tokens=300)
    except ValueError:
        # Validateur illisible : on ne bloque pas, la requête a déjà passé les
        # contrôles déterministes et l'exécution en lecture seule reste le garde-fou final.
        return {"valid": True, "issues": None}
    if parsed.get("valid") is True:
        return {"valid": True, "issues": None}
    return {"valid": False, "issues": parsed.get("issues") or "Requête jugée invalide par le validateur."}


def selected_ids_issue(sql: str, key: str, table: str) -> str | None:
    """Contrôle déterministe : la requête doit filtrer la colonne de la correspondance (`key`) avec
    selected_ids, et aucune autre. (Défaut trouvé par l'évaluation : le modèle filtrait parfois la clé
    primaire de la table, ex. returns.return_id au lieu de returns.product_id, et obtenait 0 ligne.)"""
    if "selected_ids" not in sql.lower():
        return (f"La requête n'utilise pas selected_ids : ajoute WHERE {table}.{key} IN (SELECT id FROM selected_ids).")
    col = r'(?:["`]?\w+["`]?\.)?["`]?(\w+)["`]?'
    used = re.findall(col + r"\s+IN\s*\(\s*SELECT\s+(?:\w+\.)?id\s+FROM\s+selected_ids\b", sql, re.IGNORECASE)
    used += re.findall(col + r"\s*=\s*(?:selected_ids|\w+)\.id\b", sql, re.IGNORECASE)
    used += re.findall(r"\b(?:selected_ids|\w+)\.id\s*=\s*" + col, sql, re.IGNORECASE)
    wrong = sorted({u for u in used if u.lower() not in (key.lower(), "id")})
    if wrong and key.lower() not in {u.lower() for u in used}:
        return (f"Les identifiants transmis sont des valeurs de {table}.{key}, mais la requête les compare à "
                f"{', '.join(wrong)}. Filtre la colonne {key} : WHERE {table}.{key} IN (SELECT id FROM selected_ids).")
    if not used and not re.search(rf"\b{re.escape(key)}\b", sql, re.IGNORECASE):
        return f"La requête ne filtre pas {table}.{key} avec selected_ids : WHERE {table}.{key} IN (SELECT id FROM selected_ids)."
    return None


def run(source: Source, question: str, io: StepIO | None = None) -> dict[str, Any]:
    """Génère -> valide -> exécute, avec correction à chaque rejet ou erreur, jusqu'à MAX_ATTEMPTS.
    Retourne {query, results, error, attempts, translated_question}."""
    adapter = get_adapter(source)
    assert isinstance(adapter, SQLAdapter)
    sql: str | None = None       # dernière requête produite (base d'une correction)
    issue: str | None = None
    keys: list[Any] = []
    if io and io.receives:
        keys = coerce_for_sql(io.keys, source, io.in_container or "", io.in_key or "")
    translated = to_english(question)       # identique à `question` si les modèles ouverts ne sont pas utilisés
    translated_question = translated if translated != question else None

    def shown(model_sql: str | None, executable: str | None) -> str | None:
        if not model_sql:
            return None
        base = distinct_keys_sql(model_sql, io.out_key) if io and io.sends and not io.keep_values else model_sql
        return display_sql(base, keys) if io and io.receives else (executable or model_sql)

    executable: str | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            sql = (generate_sql(source, adapter, question, io) if sql is None
                   else fix_sql(source, adapter, question, sql, issue or "", io))
        except _INFRA_ERRORS:
            raise
        except Exception as exc:
            issue = f"Génération impossible : {exc}"
            continue

        executable, notes = sql, []
        if io and io.sends and not io.keep_values:   # dédoublonnage de la clé transmise, par le code
            deduplicated = distinct_keys_sql(executable, io.out_key)
            if deduplicated != executable.strip().rstrip(";").strip():
                executable, notes = deduplicated, notes + [DEDUP_NOTE]
        if io and io.receives:         # identifiants de l'étape précédente, injectés par le code
            executable = with_selected_ids(executable, adapter.ids_cte(keys))
            notes = notes + [   # le validateur doit savoir QUELLES valeurs contient selected_ids (défaut trouvé par l'évaluation)
                f"(Note : la table temporaire selected_ids(id) contient déjà les valeurs de {io.in_container}.{io.in_key} "
                f"sélectionnées par l'étape précédente ; le filtre {io.in_container}.{io.in_key} IN "
                "(SELECT id FROM selected_ids) est donc le bon.)"]
        if executable == sql:
            executable = None

        if io and (io.sends or io.keep_values):
            truncation = limit_issue(sql, question)
            if truncation:
                issue = truncation
                continue
        if io and io.receives:
            wrong_column = selected_ids_issue(sql, io.in_key or "", io.in_container or "")
            if wrong_column:
                issue = wrong_column
                continue
        validation = validate_sql(source, adapter, question, sql, executable, notes)
        if not validation["valid"]:
            issue = validation["issues"]
            continue

        try:
            # étape intermédiaire : toutes les lignes (identifiants) doivent passer, jusqu'à MAX_JOIN_KEYS
            rows = adapter.execute(executable or sql,
                                   max_rows=MAX_JOIN_KEYS if io and (io.sends or io.keep_values) else None)
        except _INFRA_ERRORS:
            raise
        except Exception as exc:
            issue = str(exc)
            continue

        if io and io.sends and rows and not any(io.out_key in row for row in rows):
            issue = f"La requête ne retourne pas la colonne '{io.out_key}' attendue par l'étape suivante."
            continue
        if io and io.keep_values and io.receives and rows and not any(io.in_key in row for row in rows):
            issue = (f"Mode combinaison : la requête doit aussi retourner la colonne de liaison '{io.in_key}' "
                     "pour réunir ses résultats avec ceux de l'étape précédente.")
            continue

        return {"query": shown(sql, executable), "results": rows, "error": None, "attempts": attempt,
                "translated_question": translated_question}

    return {"query": shown(sql, executable), "results": [], "error": issue, "attempts": MAX_ATTEMPTS,
            "translated_question": translated_question}
