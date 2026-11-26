"""Description du schéma des sources pour les prompts des agents (requêtes, routeur, planificateur).

Chaque colonne / champ est décrit avec son type ET, quand c'est utile, ses
valeurs EXACTES : l'énumération complète pour une colonne à peu de valeurs
(« produit_endommage », sans accent, avec tiret bas), sinon quelques exemples.
Sans cela, un modèle écrit « produit endommagé » et le filtre ne trouve rien.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..sources.registry import Source, ready_sources

# Colonnes dont on n'envoie jamais d'exemples au LLM (données personnelles / secrets).
_PRIVATE_TOKENS = {"email", "mail", "phone", "tel", "telephone", "password", "passwd", "motdepasse",
                   "token", "secret", "iban", "card", "carte", "cvv"}
_EXAMPLE_TYPES = {"string", "text", "date", "datetime", "varchar", "char", "unknown", "mixed"}


def _is_private(name: str) -> bool:
    tokens = set(re.split(r"[^a-z0-9]+", name.lower()))
    return bool(tokens & _PRIVATE_TOKENS)


def _fmt(values: list[Any]) -> str:
    return ", ".join(json.dumps(v, ensure_ascii=False) for v in values)


def describe_field(name: str, type_: str, sample_values: list[Any] | None = None,
                   distinct_values: list[Any] | None = None, lang: str = "fr") -> str:
    base = f"{name}:{type_ or 'unknown'}"
    if _is_private(name):
        return base
    if distinct_values:
        label = "possible values" if lang == "en" else "valeurs possibles"
        return f"{base} ({label}: {' | '.join(json.dumps(v, ensure_ascii=False) for v in distinct_values)})"
    if sample_values and (type_ or "unknown").lower().split("(")[0] in _EXAMPLE_TYPES:
        return f"{base} ({'e.g.' if lang == 'en' else 'ex :'} {_fmt(sample_values[:3])})"
    return base


def schema_summary(source: Source, lang: str = "fr") -> str:
    """Tables (ou collections) d'UNE source, avec colonnes typées et valeurs exactes."""
    lines = []
    for item in source.containers():
        cols = item.get("columns") or item.get("fields") or []
        described = ", ".join(
            describe_field(c.get("name", ""), c.get("type", "unknown"), c.get("sample_values"), c.get("distinct_values"), lang)
            for c in cols
        )
        lines.append(f"- {item.get('name', '')}({described})")
    if lines:
        return "\n".join(lines)
    if source.family == "sql":
        return "No table documented." if lang == "en" else "Aucune table documentée."
    return "No collection documented." if lang == "en" else "Aucune collection documentée."


def source_header(source: Source) -> str:
    """Ligne d'identification d'une source pour les prompts : id, nom, moteur."""
    noun = "tables" if source.family == "sql" else "collections"
    return f"Source « {source.id} » — {source.name} ({source.label}, {len(source.containers())} {noun})"


def catalog_summary(sources: list[Source] | None = None, detailed: bool = False) -> str:
    """Toutes les sources : en-tête, puis tables/collections (noms de colonnes seulement,
    ou description complète avec `detailed`). Utilisé par le routeur et le planificateur."""
    blocks = []
    for source in (sources if sources is not None else ready_sources()):
        if detailed:
            body = schema_summary(source)
        else:
            body = "\n".join(
                f"- {c.get('name', '')}({', '.join(x.get('name', '') for x in (c.get('columns') or c.get('fields') or []))})"
                for c in source.containers()
            )
        blocks.append(f"{source_header(source)}\n{body}")
    return "\n\n".join(blocks) or "Aucune source de données."
