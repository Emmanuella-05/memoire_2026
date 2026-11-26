"""Agent MongoDB, à part entière, pour UNE source MongoDB (serveur ou export JSON) :
il connaît le schéma inféré, génère le pipeline d'agrégation, le VALIDE avant de
l'exécuter, l'exécute, et se corrige en cas de rejet ou d'erreur.

Symétrique de sql_agent.py.

Pipeline par tentative (3 au maximum) :
  1. génération (ou correction de la tentative précédente)
  2. validation déterministe : collection connue, aucun opérateur d'écriture,
     de code JavaScript ou d'administration, à aucune profondeur
     (tools.mongo_tools.pipeline_rejection_reason)
  3. validation sémantique : le LLM vérifie que le pipeline répond à la question
  4. exécution, seulement si les validations passent

Étape d'une chaîne multi-bases (voir tools/hybrid_tools.StepIO) :
  - l'étape REÇOIT des identifiants : le code place {"$match": {clé: {"$in": [...]}}} en tête ;
  - l'étape TRANSMET des identifiants : le pipeline doit renvoyer la clé, dédoublonnée par le code.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ..llm import LLMError, claude_json, fix_with_open_models, open_chat, open_models_enabled
from ..sources.adapters import MongoAdapter, get_adapter
from ..sources.registry import Source
from ..tools.catalog_tools import DataSourceUnavailable, get_path
from ..tools.hybrid_tools import (
    limit_issue,
    DEDUP_NOTE,
    MAX_JOIN_KEYS,
    StepIO,
    coerce_for_mongo,
    display_pipeline,
    distinct_keys_pipeline,
    with_selected_keys,
)
from ..tools.mongo_fields import pipeline_field_issues
from ..tools.mongo_normalizer import normalize_mongo_output
from ..tools.rag_tools import context as rag_context
from ..tools.schema_tools import schema_summary
from ..tools.translate_tools import to_english, translate_context_enabled

MAX_ATTEMPTS = 3
_INFRA_ERRORS = (LLMError, DataSourceUnavailable)

# --- Modèles ouverts (Qwen2.5-Coder) : le modèle écrit une commande mongosh naturelle pour lui ; le
# convertisseur (tools/mongo_normalizer.py) en tire (collection, pipeline), même si la sortie est incomplète
# (filtre seul, étape seule, `find` absent, syntaxe JavaScript...). Les contrôles déterministes
# (collection connue, opérateurs interdits, champs existants) s'appliquent ensuite.
OPEN_GENERATE_SYSTEM_PROMPT = """You are the MongoDB query agent of DataTalk.
You receive the MongoDB collections (fields with types and exact possible values), optional business rules, and a question.
Write ONE read-only MongoDB command that answers it, in mongosh syntax:
  db.<collection>.find(<filter>, <projection>).sort(...).limit(...)
  db.<collection>.aggregate([ <stages> ])
Rules:
- ALWAYS start with db.<collection>. and use ONLY collections and fields listed in the schema.
- Use aggregate() for grouping, counting, averages, joins ($lookup) and any computed result; find() for simple filters.
- Each pipeline stage contains exactly one operator. Never use $out, $merge, $function, $accumulator or $where.
- For fields with listed possible values, use those values exactly as written.
- Fields of type date or objectId are compared with extended JSON: {"$date": "2024-01-31"} or {"$oid": "<24 hex chars>"}.
Reply with ONLY the command inside one ```javascript code block, nothing else.

Examples:
Question: customers living in Paris
```javascript
db.customers.find({"city": "Paris"})
```
Question: number of orders per customer, highest first
```javascript
db.orders.aggregate([{"$group": {"_id": "$customer_id", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}])
```"""

OPEN_FIX_PROMPT_TEMPLATE = """MongoDB schema:
{schema}

Business rules:
{rules}

Question: {question}

This command was rejected:
db.{collection}.aggregate({pipeline})

Reason:
{issue}
{requirement}
Write the corrected command (same format: only one ```javascript code block)."""

GENERATE_SYSTEM_PROMPT = """Tu es l'agent MongoDB de DataTalk.
Tu reçois le schéma inféré des collections MongoDB disponibles, du contexte
documentaire optionnel et une question en langage naturel. Tu dois produire
UN pipeline d'agrégation MongoDB (lecture seule : aucune étape $out/$merge,
aucun $function/$accumulator/$where) qui répond à la question. Chaque étape
du pipeline contient un seul opérateur.
Les champs de type « date » ou « objectId » se comparent avec le JSON étendu :
{"$date": "2024-01-31"} ou {"$date": "2024-01-31T00:00:00Z"} pour une date,
{"$oid": "<24 caractères hexadécimaux>"} pour un objectId (jamais une chaîne simple).
Un champ de type texte peut contenir une date ou un nombre écrit en texte : déduis son
format des exemples de valeurs et convertis-le ($toDate, $dateFromString, $toDouble)
avant de calculer ou de comparer. N'utilise que les champs du schéma.

Réponds STRICTEMENT avec un JSON de la forme :
{"collection": "<nom_collection>", "pipeline": [<étapes d'agrégation>]}
Aucun texte, aucune explication, aucun bloc markdown hors de ce JSON."""

VALIDATE_SYSTEM_PROMPT = """Tu es le validateur MongoDB de DataTalk.
On te donne le schéma des collections MongoDB, une question, et un pipeline
d'agrégation généré pour y répondre. Vérifie que :
- le pipeline répond effectivement à la question posée
- les champs référencés existent dans le schéma
- les comparaisons/filtres sont cohérents avec le type de chaque champ
  (ex: pas de comparaison numérique sur un champ string)
- les étapes ($group, $lookup, $unwind...) ont un sens métier

Réponds STRICTEMENT avec un JSON de la forme :
{"valid": true} ou {"valid": false, "issues": "<explication courte>"}
Aucun texte hors de ce JSON."""

FIX_PROMPT_TEMPLATE = """Base MongoDB : {header}

Schéma :
{schema}

Question: {question}

Le pipeline MongoDB suivant a été rejeté :
Collection: {collection}
Pipeline: {pipeline}

Raison :
{issue}
{join_requirement}
Corrige le pipeline. Réponds STRICTEMENT avec le même format JSON :
{{"collection": "<nom_collection>", "pipeline": [<étapes corrigées>]}}"""


SELECTED_KEYS_NOTE = (
    "(Note : le filtre sur les identifiants sélectionnés par l'étape précédente est déjà appliqué "
    "automatiquement en tête du pipeline.)"
)


def _requirement(io: StepIO | None) -> str:
    """Consignes propres à une étape d'une chaîne multi-bases."""
    if not io:
        return ""
    parts = []
    if io.receives:
        parts.append(
            f"Utilise la collection '{io.in_container}'. Un filtre sur le champ '{io.in_key}' (identifiants déjà "
            "sélectionnés par l'étape précédente) est appliqué AUTOMATIQUEMENT avant ton pipeline : n'écris pas ce "
            "filtre et aucun identifiant."
        )
    if io.keep_values:
        keys = [k for k in (io.out_key, io.in_key) if k]
        parts.append(
            "Mode combinaison : les résultats de cette étape seront réunis avec ceux des autres bases par le code, "
            f"qui fera ensuite le calcul final. Renvoie à la racine du résultat le ou les champs de liaison "
            f"({', '.join(repr(k) for k in keys)}) ET les valeurs demandées par la sous-question, avec des noms "
            "explicites. Si la sous-question demande une valeur par entité (nombre, somme, moyenne), fais $group sur "
            "le champ de liaison puis $project pour le remettre à la racine. Pour une moyenne, renvoie la somme et le nombre par entité, pas la moyenne. Ne fais pas le calcul final et "
            "n'ajoute jamais de $limit."
        )
    elif io.sends:
        parts.append(
            f"Cette étape alimente l'étape suivante : retourne, pour les documents de la collection {io.out_container} "
            f"qui répondent à la question, le champ '{io.out_key}' à la racine du résultat. Les doublons sont éliminés "
            "automatiquement : n'ajoute pas de $group pour dédoublonner. N'ajoute jamais de $limit (sauf si la question "
            "demande explicitement un « top N ») : TOUS les documents doivent être transmis. Si la condition porte sur un calcul par "
            f"entité (moyenne, somme, nombre), fais ce calcul avec $group sur '{io.out_key}', filtre dessus, puis "
            f"$project pour renvoyer '{io.out_key}' à la racine."
        )
    return "\n\n" + "\n".join(parts) if parts else ""


def _open_requirement(io: StepIO | None) -> str:
    if not io:
        return ""
    parts = []
    if io.receives:
        parts.append(f"Use collection '{io.in_container}'. A filter on field '{io.in_key}' (identifiers already selected "
                     "by the previous step) is applied AUTOMATICALLY before your pipeline: do not write that filter and "
                     "never write identifiers.")
    if io.sends:
        parts.append(f"This step feeds the next one: for the documents of collection {io.out_container} that answer the "
                     f"question, return field '{io.out_key}' at the root of the result. Duplicates are removed "
                     "automatically: do NOT add a $group just to deduplicate. Never add $limit (unless the question "
                     "explicitly asks for a top N): ALL documents must be passed on. If the condition depends on a per-entity "
                     f"computation (average, sum, count), compute it with $group on '{io.out_key}', filter on it, then "
                     f"$project to return '{io.out_key}' at the root.")
    return "\n\n" + "\n".join(parts) if parts else ""


def _read_pipeline(parsed: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    collection, pipeline = parsed.get("collection"), parsed.get("pipeline")
    if not isinstance(collection, str) or not isinstance(pipeline, list):
        raise ValueError("La réponse du modèle doit contenir 'collection' (texte) et 'pipeline' (liste).")
    return collection, pipeline


def _open_rules(source: Source, question: str) -> str:
    ctx = rag_context(question, database=source.id)
    if ctx.strip() and translate_context_enabled():
        ctx = to_english(ctx)
    return ctx.strip() or "(none)"


def _convert(adapter: MongoAdapter, raw: str, io: StepIO | None) -> tuple[str, list[dict[str, Any]]]:
    """Commande brute du modèle -> (collection, pipeline). Lève ValueError si inexploitable (=> correction)."""
    default = (io.in_container or io.out_container) if io else None
    return normalize_mongo_output(raw, adapter.known_collections(), default, adapter.fields_by_collection(),
                                  extended_json=adapter.is_server)


def generate_pipeline(source: Source, adapter: MongoAdapter, question: str,
                      io: StepIO | None = None) -> tuple[str, list[dict[str, Any]]]:
    if open_models_enabled():
        prompt = (
            f"MongoDB schema:\n{schema_summary(source, 'en')}\n\n"
            f"Business rules:\n{_open_rules(source, question)}\n\n"
            f"Question: {to_english(question)}{_open_requirement(io)}"
        )
        return _convert(adapter, open_chat(prompt, system=OPEN_GENERATE_SYSTEM_PROMPT, role="mongo", max_tokens=700), io)
    prompt = (
        f"Base MongoDB : {source.name}\n\n"
        f"Schéma :\n{schema_summary(source)}\n\n"
        f"Contexte documentaire:\n{rag_context(question, database=source.id)}\n\n"
        f"Question: {question}{_requirement(io)}"
    )
    return _read_pipeline(claude_json(prompt, system=GENERATE_SYSTEM_PROMPT, max_tokens=700))


def fix_pipeline(source: Source, adapter: MongoAdapter, question: str, collection: str,
                 pipeline: list[dict[str, Any]], issue: str,
                 io: StepIO | None = None) -> tuple[str, list[dict[str, Any]]]:
    if fix_with_open_models():
        prompt = OPEN_FIX_PROMPT_TEMPLATE.format(
            schema=schema_summary(source, "en"), rules=_open_rules(source, question), question=to_english(question),
            collection=collection, pipeline=json.dumps(pipeline, ensure_ascii=False, default=str), issue=issue,
            requirement=_open_requirement(io),
        )
        return _convert(adapter, open_chat(prompt, system=OPEN_GENERATE_SYSTEM_PROMPT, role="mongo", max_tokens=700), io)
    prompt = FIX_PROMPT_TEMPLATE.format(
        header=source.name, schema=schema_summary(source), question=question, collection=collection,
        pipeline=json.dumps(pipeline, ensure_ascii=False, default=str), issue=issue,
        join_requirement=_requirement(io),
    )
    return _read_pipeline(claude_json(prompt, system=GENERATE_SYSTEM_PROMPT, max_tokens=700))


def validate_pipeline(source: Source, adapter: MongoAdapter, question: str, collection: str,
                      pipeline: list[dict[str, Any]], executable: list[dict[str, Any]] | None = None,
                      notes: list[str] | None = None) -> dict[str, Any]:
    """Validation : déterministe (collection connue, opérateurs interdits, champs existants avec les
    modèles ouverts), puis sémantique (LLM). `executable` est le pipeline réellement exécuté."""
    reason = adapter.check(collection, executable or pipeline)
    if not reason and open_models_enabled() and os.getenv("DATATALK_MONGO_FIELD_CHECK", "1").strip().lower() \
            not in ("0", "false", "off", "no"):
        reason = pipeline_field_issues(collection, pipeline, adapter.fields_by_collection())
    if reason:
        return {"valid": False, "issues": reason}

    note_text = "".join(f"\n{n}" for n in (notes or []))
    prompt = (
        f"Base MongoDB : {source.name}\n\nSchéma :\n{schema_summary(source)}\n\n"
        f"Question: {question}{note_text}\n\n"
        f"Collection: {collection}\nPipeline: {json.dumps(pipeline, ensure_ascii=False, default=str)}"
    )
    try:
        parsed = claude_json(prompt, system=VALIDATE_SYSTEM_PROMPT, max_tokens=300)
    except ValueError:
        # Validateur illisible : on ne bloque pas, le pipeline a déjà passé les contrôles
        # déterministes et l'exécution reste le garde-fou final.
        return {"valid": True, "issues": None}
    if parsed.get("valid") is True:
        return {"valid": True, "issues": None}
    return {"valid": False, "issues": parsed.get("issues") or "Pipeline jugé invalide par le validateur."}


def run(source: Source, question: str, io: StepIO | None = None) -> dict[str, Any]:
    """Génère -> valide -> exécute, avec correction à chaque rejet ou erreur, jusqu'à MAX_ATTEMPTS.
    Retourne {query, collection, pipeline, results, error, attempts, translated_question}."""
    adapter = get_adapter(source)
    assert isinstance(adapter, MongoAdapter)
    current: tuple[str, list[dict[str, Any]]] | None = None
    issue: str | None = None
    keys: list[Any] = []
    if io and io.receives:
        keys = coerce_for_mongo(io.keys, source, io.in_container or "", io.in_key or "")
    translated = to_english(question)       # identique à `question` si les modèles ouverts ne sont pas utilisés
    translated_question = translated if translated != question else None

    def build(pipeline: list[dict[str, Any]]) -> tuple[list[dict[str, Any]] | None, list[str]]:
        executable, notes = list(pipeline), []
        if io and io.sends and not io.keep_values:
            deduplicated = distinct_keys_pipeline(executable, io.out_key)
            if deduplicated != executable:
                executable, notes = deduplicated, notes + [DEDUP_NOTE]
        if io and io.receives:
            executable = with_selected_keys(executable, io.in_key, keys)
            notes = notes + [f"(Note : un filtre sur {io.in_container}.{io.in_key}, avec les valeurs sélectionnées par "
                             "l'étape précédente, est déjà appliqué automatiquement en tête du pipeline.)"]
        return (executable if executable != pipeline else None), notes

    def result(collection: str | None, pipeline: list[dict[str, Any]] | None, rows: list[dict[str, Any]],
               error: str | None, attempts: int) -> dict[str, Any]:
        shown = None
        if pipeline is not None:
            executable, _ = build(pipeline)
            shown = display_pipeline(executable, keys) if (executable and io and io.receives) else (executable or pipeline)
        return {
            "query": f"db.{collection}.aggregate({json.dumps(shown, ensure_ascii=False, default=str)})" if collection else None,
            "collection": collection, "pipeline": shown, "results": rows, "error": error, "attempts": attempts,
            "translated_question": translated_question,
        }

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            current = (
                generate_pipeline(source, adapter, question, io) if current is None
                else fix_pipeline(source, adapter, question, current[0], current[1], issue or "", io)
            )
        except _INFRA_ERRORS:
            raise
        except Exception as exc:
            issue = f"Génération impossible : {exc}"
            continue
        collection, pipeline = current

        if io and io.receives and collection != io.in_container:
            issue = (f"Utilise la collection '{io.in_container}' : c'est elle qui porte la clé '{io.in_key}' "
                     "sur laquelle les identifiants de l'étape précédente sont filtrés.")
            continue
        if io and (io.sends or io.keep_values):
            truncation = limit_issue(json.dumps(pipeline, default=str), question, mongo=True)
            if truncation:
                issue = truncation
                continue
        executable, notes = build(pipeline)

        validation = validate_pipeline(source, adapter, question, collection, pipeline, executable, notes)
        if not validation["valid"]:
            issue = validation["issues"]
            continue

        try:
            rows = adapter.execute(collection, executable or pipeline,
                                   max_rows=MAX_JOIN_KEYS if io and (io.sends or io.keep_values) else None)
        except _INFRA_ERRORS:
            raise
        except Exception as exc:
            issue = str(exc)
            continue

        if io and io.sends and rows and not any(get_path(row, io.out_key) is not None for row in rows):
            issue = f"Le pipeline ne retourne pas le champ '{io.out_key}' attendu par l'étape suivante."
            continue
        if io and io.keep_values and io.receives and rows and not any(get_path(row, io.in_key) is not None
                                                                       for row in rows):
            issue = (f"Mode combinaison : le pipeline doit aussi renvoyer le champ de liaison '{io.in_key}' à la "
                     "racine pour réunir ses résultats avec ceux de l'étape précédente.")
            continue

        return result(collection, pipeline, rows, None, attempt)

    return result(current[0] if current else None, current[1] if current else None, [], issue, MAX_ATTEMPTS)
