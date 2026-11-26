"""Agent catalogue : répond aux questions sur les DONNÉES DISPONIBLES (quelles bases, quelles
tables, quels indicateurs ou KPI on peut calculer, quelles questions poser...), à partir de la
description des sources, des correspondances confirmées et des règles métier. Aucune requête
n'est exécutée et aucun chiffre ne doit être inventé.
"""

from __future__ import annotations

from typing import Any

from ..llm import LLMError, claude_generate
from ..sources.registry import ready_sources
from ..tools.catalog_tools import BUSINESS_RULES_FILE, describe_mapping, load_json, load_mappings
from ..tools.schema_tools import catalog_summary

SYSTEM_PROMPT = """Tu es DataTalk, un assistant d'analyse de données. On te donne la description des
sources de données disponibles (moteur, tables ou collections, colonnes, valeurs possibles, nombre
de lignes), les correspondances qui relient les sources entre elles, et les règles métier.
Réponds dans la langue de la question (français par défaut) à la question de l'utilisateur sur ces données :
- appuie-toi UNIQUEMENT sur la description fournie ; ne donne AUCUNE valeur chiffrée issue des
  données (tu ne les as pas calculées) ; tu peux citer le nombre de lignes indiqué ;
- pour des indicateurs (KPI), regroupe-les par thème, dis de quelle(s) base(s) ils viennent et
  comment ils se calculent (colonnes, règles métier) ; signale ceux qui croisent plusieurs bases ;
- termine par 3 à 5 exemples de questions que l'utilisateur peut poser à DataTalk.
Mise en forme : titres courts, listes, tableaux si utile."""


def catalog_node(state: dict[str, Any]) -> dict[str, Any]:
    chosen = set(state["route"]["sources"])
    sources = [s for s in ready_sources() if s.id in chosen] or ready_sources()
    active = {s.id for s in ready_sources()}
    mappings = [m for m in load_mappings() if m["left"]["source"] in active and m["right"]["source"] in active]
    rules = load_json(BUSINESS_RULES_FILE, {"rules": []}).get("rules", [])
    prompt = (
        f"Sources :\n\n{catalog_summary(sources, detailed=True)}\n\n"
        f"Correspondances confirmées :\n" + ("\n".join(f"- {describe_mapping(m)}" for m in mappings) or "aucune")
        + "\n\nRègles métier :\n" + ("\n".join(f"- {r}" for r in rules) or "aucune")
        + f"\n\nQuestion : {state['question']}"
    )
    try:
        answer = claude_generate(prompt, system=SYSTEM_PROMPT, max_tokens=1500).strip()
    except LLMError:
        raise
    return {"answer": answer or "La description des sources n'a pas pu être rédigée.", "status": "ok",
            "merged_results": [], "error": None, "join_stats": None, "plan": None}
