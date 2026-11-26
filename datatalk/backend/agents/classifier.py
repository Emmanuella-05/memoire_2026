"""Agent routeur : détermine quelle(s) source(s) de données interroger.

Premier nœud du graphe. Il reçoit le catalogue de TOUTES les sources prêtes
(id, moteur, tables ou collections et leurs colonnes) et les correspondances
confirmées entre sources, puis choisit :
  - UNE source  -> l'agent de requête de cette source répond seul ;
  - PLUSIEURS   -> le planificateur découpe la question en une chaîne d'étapes.

S'il n'y a qu'une source, aucune décision à prendre : pas d'appel au LLM.
Si le modèle ne rend pas une réponse exploitable, on ne devine pas : le nœud
renvoie une erreur explicite (state['error']) traitée par result_merger.
"""

from __future__ import annotations

from typing import Any

from ..llm import claude_json
from ..sources.registry import ready_sources
from ..tools.catalog_tools import DataSourceUnavailable, describe_mapping, load_mappings
from ..tools.schema_tools import catalog_summary

MAX_SOURCES_PER_QUESTION = 4

SYSTEM_PROMPT = """Tu es le routeur du système DataTalk.
Plusieurs bases de données (« sources ») sont disponibles : SQLite, PostgreSQL,
MySQL ou MongoDB. Pour chacune, on te donne son identifiant, son moteur et ses
tables ou collections avec leurs colonnes. On te donne aussi les correspondances
(clés communes) qui relient deux sources.

Commence par le type de question (« mode ») :
- "donnees" : la question demande des VALEURS calculées dans les bases (un nombre, une liste,
  un classement, un total, une moyenne...) ; il faudra exécuter des requêtes ;
- "catalogue" : la question porte sur les données DISPONIBLES elles-mêmes, pas sur leurs valeurs
  (quelles bases ou tables existent, que contient une base, quels indicateurs ou KPI on peut
  calculer, quelles questions on peut poser, comment les bases sont reliées...) ; on y répond
  à partir de la description des sources, sans requête.

Puis choisis la ou les sources NÉCESSAIRES :
- une seule source si toutes les informations utiles s'y trouvent (cas le plus fréquent) ;
- plusieurs sources seulement si la question combine des informations rangées
  dans des sources différentes (au plus 4) ;
- n'ajoute jamais une source « au cas où » ;
- en mode "catalogue", cite les sources concernées par la question (toutes si elle porte sur l'ensemble).

Réponds STRICTEMENT avec un JSON de la forme :
{"mode": "donnees" | "catalogue", "sources": ["<id de source>", ...], "reason": "<justification courte>"}
Aucun texte hors de ce JSON."""


def _match_source(value: Any, ids: dict[str, str]) -> str | None:
    """Accepte l'id exact, ou le nom / l'id écrit avec d'autres majuscules."""
    if not isinstance(value, str):
        return None
    return ids.get(value.strip().lower())


def route(question: str) -> dict[str, Any]:
    """Retourne {"sources": [...], "reason": ...} ; lève ValueError si la réponse du modèle
    reste inexploitable (LLMError si l'API est indisponible)."""
    sources = ready_sources()
    ids = {s.id.lower(): s.id for s in sources} | {s.name.lower(): s.id for s in sources}
    active = {s.id for s in sources}
    usable = [m for m in load_mappings() if m["left"]["source"] in active and m["right"]["source"] in active]
    mappings = "\n".join(f"- {describe_mapping(m)}" for m in usable) or "Aucune correspondance confirmée."
    prompt = f"Sources :\n\n{catalog_summary(sources)}\n\nCorrespondances confirmées :\n{mappings}\n\nQuestion : {question}"
    parsed = claude_json(prompt, system=SYSTEM_PROMPT, max_tokens=300)
    mode = str(parsed.get("mode", "donnees")).strip().lower()
    mode = "catalogue" if mode.startswith("catalog") else "donnees"
    raw = parsed.get("sources")
    if isinstance(raw, str):
        raw = [raw]
    if mode == "catalogue" and not raw:
        raw = [s.id for s in sources]          # question sur l'ensemble des données disponibles
    if not isinstance(raw, list):
        raise ValueError(f"Réponse inattendue du routeur : {parsed!r}")
    chosen: list[str] = []
    for value in raw:
        source_id = _match_source(value, ids)
        if source_id is None:
            raise ValueError(f"Le routeur a cité une source inconnue : {value!r}")
        if source_id not in chosen:
            chosen.append(source_id)
    if not chosen:
        raise ValueError("Le routeur n'a choisi aucune source.")
    if mode == "donnees" and len(chosen) > MAX_SOURCES_PER_QUESTION:
        raise ValueError(f"Le routeur a choisi {len(chosen)} sources (au plus {MAX_SOURCES_PER_QUESTION}).")
    return {"mode": mode, "sources": chosen, "reason": str(parsed.get("reason", ""))}


def classifier_node(state: dict[str, Any]) -> dict[str, Any]:
    """Nœud LangGraph : lit state['question'], écrit route (sources choisies) et, pour
    une seule source, directement le plan à une étape ; ou error si le routage échoue."""
    sources = ready_sources()
    if not sources:
        raise DataSourceUnavailable("Aucune source de données active et prête : ajoutez ou activez une base (SQLite, PostgreSQL, "
                                    "MySQL ou MongoDB) dans « Sources de données ».")
    if len(sources) == 1:
        result = {"mode": "donnees", "sources": [sources[0].id], "reason": "Une seule source de données est disponible."}
    else:
        try:
            result = route(state["question"])
        except ValueError as exc:
            return {"error": f"Impossible de déterminer quelle base interroger : {exc}"}
    update: dict[str, Any] = {"route": result}
    if result.get("mode") == "catalogue":
        return update                          # réponse à partir de la description des sources (catalog_agent)
    if len(result["sources"]) == 1:
        update["plan"] = {"steps": [{"source": result["sources"][0], "question": state["question"],
                                     "in": None, "out": None}], "decomposed": False}
    return update
