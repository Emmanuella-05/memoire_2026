"""Agent result merger : dernier nœud du graphe.

Constate l'état final de la chaîne d'étapes (ok / aucune donnée / erreur), fusionne
au besoin les deux dernières étapes, et rédige la réponse en langage naturel.

Les échecs ne sont jamais déguisés en « aucune donnée » : une erreur de
requête, de relation entre bases ou de plan produit un message explicite qui
nomme l'étape et la base en cause, avec status = "error".
"""

from __future__ import annotations

from typing import Any

from ..llm import LLMError, claude_generate
from .combiner import combine
from ..sources.registry import get_source
from ..tools.catalog_tools import DataSourceUnavailable, get_path, merge_results

SYSTEM_PROMPT = """Tu es l'agent de synthèse de DataTalk.
On te donne la question de l'utilisateur et des données brutes (résultats
de requêtes sur une ou plusieurs bases). Rédige une réponse claire et concise en
langage naturel, DANS LA LANGUE DE LA QUESTION (français par défaut), qui répond
directement à la question à partir de ces données. Commence par la réponse elle-même
(valeur, nom, liste), puis éventuellement une courte explication. Recopie les valeurs
telles qu'elles figurent dans les données : nombres sans séparateur de milliers, avec
le séparateur décimal de la langue de la question. Ne mentionne pas les requêtes techniques.
Si des remarques techniques sont fournies, signale brièvement celles qui
limitent la fiabilité de la réponse (lignes sans correspondance, etc.)."""


def _label(source_id: str) -> str:
    try:
        source = get_source(source_id)
        return f"{source.name} ({source.label})"
    except DataSourceUnavailable:
        return source_id


def _has_key(rows: list[dict[str, Any]], key: str) -> bool:
    return any(get_path(row, key) is not None for row in rows)


def _failure(message: str) -> dict[str, Any]:
    return {"rows": [], "status": "error", "message": message, "stats": None}


def merge(state: dict[str, Any]) -> dict[str, Any]:
    """Retourne {"rows", "status", "message", "stats"}.
    status : "ok" | "no_data" | "error" ; message : explication (hors "ok")."""
    if state.get("error"):
        return _failure(state["error"])
    plan = state.get("plan")
    if not plan:
        return _failure(state.get("join_error") or "Aucun plan d'exécution n'a pu être établi.")
    specs = plan["steps"]
    results = state.get("steps") or []
    multi = len(specs) > 1

    for i, (spec, res) in enumerate(zip(specs, results), start=1):
        where = f"Étape {i} ({_label(spec['source'])})" if multi else f"La requête sur {_label(spec['source'])}"
        if res.get("error"):
            return _failure(f"{where} : échec après {res.get('attempts')} tentative(s) : {res['error']}")
        if res.get("key_error"):
            return _failure(f"{where} : {res['key_error']}")
        if spec.get("out") and not res.get("keys"):
            return {"rows": [], "status": "no_data", "stats": None, "message": (
                f"Aucune donnée de {_label(spec['source'])} ne correspond aux critères de l'étape {i} "
                f"(« {spec['question']} ») : rien à transmettre à l'étape suivante.")}
    if len(results) < len(specs):
        return _failure("La chaîne d'étapes s'est arrêtée avant la fin.")

    if plan.get("combine"):                       # réunion des valeurs de plusieurs bases + calcul final
        return combine(state["question"], plan, results)

    last_spec, last = specs[-1], results[-1]
    rows = last.get("results") or []
    if not rows:
        message = (f"Aucune donnée de {_label(last_spec['source'])} ne correspond à cette question."
                   if not multi else
                   f"{len(results[-2].get('keys') or [])} identifiant(s) transmis à {_label(last_spec['source'])}, "
                   f"mais aucune donnée ne correspond pour la suite de la question (« {last_spec['question']} »).")
        return {"rows": [], "status": "no_data", "stats": None, "message": message}

    if multi:
        prev_spec, prev = specs[-2], results[-2]
        prev_rows = prev.get("results") or []
        left_key, right_key = prev_spec["out"]["key"], last_spec["in"]["key"]
        # Jointure en mémoire seulement si l'étape précédente apporte d'autres colonnes que la clé
        if prev_rows and _has_key(prev_rows, left_key) and _has_key(rows, right_key) \
                and any(len(r) > 1 for r in prev_rows[:5]):
            try:
                merged, stats = merge_results(prev_rows, rows, left_key, right_key, "inner",
                                              right_prefix=f"{last_spec['source']}_")
            except Exception as exc:
                return _failure(f"Erreur lors de la jointure entre les deux dernières étapes : {exc}")
            if merged:
                return {"rows": merged, "status": "ok", "message": None, "stats": stats}
    return {"rows": rows, "status": "ok", "message": None, "stats": None}


def _remarks(stats: dict[str, Any] | None) -> str:
    if not stats:
        return ""
    notes = []
    if stats["unmatched_left_rows"]:
        notes.append(f"{stats['unmatched_left_rows']} ligne(s) de l'avant-dernière étape sans correspondance")
    if stats["unmatched_right_rows"]:
        notes.append(f"{stats['unmatched_right_rows']} ligne(s) de la dernière étape sans correspondance")
    if stats["one_to_many"]:
        notes.append("relation un-à-plusieurs : une ligne peut apparaître plusieurs fois")
    return "\n\nRemarques techniques : " + " ; ".join(notes) if notes else ""


MAX_ROWS_FOR_ANSWER = 50
MAX_CELL_CHARS = 200          # textes longs (descriptions, avis) coupés : la réponse n'a besoin que des valeurs
MAX_DATA_CHARS = 12_000       # ~4 000 tokens : tient dans les petites fenêtres et les quotas par requête


def _extract(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], bool]:
    """Extrait des données pour le rédacteur, borné en taille (lignes, longueur des cellules, total)."""
    def short(v: Any) -> Any:
        return v[:MAX_CELL_CHARS] + "…" if isinstance(v, str) and len(v) > MAX_CELL_CHARS else v
    out, size, cut = [], 0, False
    for row in rows[:MAX_ROWS_FOR_ANSWER]:
        item = {k: short(v) for k, v in row.items()}
        size += len(str(item))
        if out and size > MAX_DATA_CHARS:
            break
        out.append(item)
        cut = cut or any(isinstance(v, str) and len(v) > MAX_CELL_CHARS for v in row.values())
    return out, cut


def write_answer(question: str, rows: list[dict[str, Any]], stats: dict[str, Any] | None = None) -> str:
    extract, cut = _extract(rows)
    note = " (textes longs abrégés)" if cut else ""
    prompt = (f"Question: {question}\n\nDonnées (extrait de {len(extract)} lignes sur {len(rows)}{note}): "
              f"{extract}{_remarks(stats)}")
    try:
        text = claude_generate(prompt, system=SYSTEM_PROMPT, max_tokens=800).strip()
        if text:
            return text
        # réponse vide (défaut trouvé par l'évaluation, ex. face à une injection de consignes) : on ne laisse
        # jamais l'utilisateur sans explication
        return f"{len(rows)} résultat(s) trouvé(s) ; la réponse rédigée est vide, voir les données ci-dessous."
    except LLMError as exc:
        # Les données existent : on les renvoie même si la rédaction est impossible.
        return f"{len(rows)} résultat(s) trouvé(s). La rédaction automatique de la réponse est indisponible ({exc})."


def result_merger_node(state: dict[str, Any]) -> dict[str, Any]:
    """Nœud LangGraph terminal : écrit merged_results, answer, status, error, join_stats."""
    outcome = merge(state)
    if outcome["status"] == "ok":
        answer = write_answer(state["question"], outcome["rows"], outcome["stats"])
        error = None
    else:
        answer = outcome["message"]
        error = outcome["message"] if outcome["status"] == "error" else None
    return {
        "merged_results": outcome["rows"],
        "answer": answer,
        "status": outcome["status"],
        "error": error,
        "join_stats": outcome["stats"],
        "combine_trace": outcome.get("trace"),
    }
