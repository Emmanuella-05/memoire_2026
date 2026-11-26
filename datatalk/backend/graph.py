"""Graphe LangGraph de DataTalk : une question, une ou plusieurs bases.

    routeur ─┬─ 1 source ─────────────────────────► étape ─┐
             ├─ ≥ 2 sources ─► planificateur ─ plan ─► étape ─► étape … ─┤► rédaction
             │                               └ pas de plan ──────────────┤
             └─ échec ───────────────────────────────────────────────────┘

Le nœud « étape » s'exécute une fois par étape du plan : il lance l'agent de requête
de la source (SQL ou MongoDB), puis extrait les identifiants à transmettre à l'étape
suivante. La chaîne s'arrête dès qu'une étape échoue ou ne trouve rien à transmettre.
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from .agents import mongo_agent, sql_agent
from .agents.catalog_agent import catalog_node
from .agents.classifier import classifier_node
from .agents.join_planner import join_planner_node
from .agents.result_merger import result_merger_node
from .sources.registry import get_source
from .sources.adapters import get_adapter
from .tools.catalog_tools import normalize_for_join
from .tools.hybrid_tools import MAX_JOIN_KEYS, StepIO, extract_keys

MAX_TRANSLATION_VALUES = 200_000   # valeurs de la clé d'arrivée lues pour traduire les identifiants

MAX_QUESTION_CHARS = 2000


class DataTalkState(TypedDict, total=False):
    question: str
    route: dict[str, Any]              # {"sources": [...], "reason": ...}
    error: str | None
    plan: dict[str, Any] | None        # {"steps": [{"source", "question", "in", "out", "mapping"}], "decomposed"}
    join_error: str | None
    join_detail: str | None
    steps: list[dict[str, Any]]        # résultat de chaque étape exécutée
    merged_results: list[dict[str, Any]]
    join_stats: dict[str, Any] | None
    combine_trace: dict[str, Any] | None
    answer: str
    status: str


def _route_after_router(state: DataTalkState) -> str:
    if state.get("error"):
        return "failed"
    if (state.get("route") or {}).get("mode") == "catalogue":
        return "catalog"
    return "single" if state.get("plan") else "multi"


def _route_after_planner(state: DataTalkState) -> str:
    return "plan_ok" if state.get("plan") else "no_plan"


def _route_after_step(state: DataTalkState) -> str:
    done = state.get("steps") or []
    last = done[-1]
    if last.get("error") or last.get("key_error"):
        return "stop"
    if len(done) < len(state["plan"]["steps"]):
        return "stop" if (state["plan"]["steps"][len(done) - 1].get("out") and not last.get("keys")) else "next"
    return "stop"


def execute_step(state: DataTalkState) -> dict[str, Any]:
    """Exécute l'étape suivante du plan sur sa source, avec les identifiants de l'étape précédente."""
    done = list(state.get("steps") or [])
    spec = state["plan"]["steps"][len(done)]
    source = get_source(spec["source"])
    previous_keys = done[-1].get("keys") or [] if done else []
    translation = None
    mode = state["plan"]["steps"][len(done) - 1].get("normalize") if done else None
    if mode and previous_keys and spec.get("in"):
        previous_keys, translation = translate_keys(source, spec["in"], previous_keys, mode)
    io = StepIO(
        in_container=(spec.get("in") or {}).get("container"), in_key=(spec.get("in") or {}).get("key"),
        keys=previous_keys,
        out_container=(spec.get("out") or {}).get("container"), out_key=(spec.get("out") or {}).get("key"),
        keep_values=bool(state["plan"].get("combine")),
    )
    agent = sql_agent if source.family == "sql" else mongo_agent
    result = agent.run(source, spec["question"], io if (io.receives or io.sends) else None)
    result.update(source=source.id, source_name=source.name, kind=source.kind, question=spec["question"])
    if translation:
        result["key_translation"] = translation
    if io.sends and not result.get("error"):
        keys = extract_keys(result.get("results") or [], io.out_key)
        result["key_count"] = len(keys)
        if len(keys) > MAX_JOIN_KEYS:
            result["key_error"] = (
                f"{len(keys)} identifiants à transmettre à l'étape suivante, au-delà de la limite de "
                f"{MAX_JOIN_KEYS}. Précisez la question (filtre plus restrictif).")
        else:
            result["keys"] = keys
    return {"steps": done + [result]}


def translate_keys(source, side: dict[str, str], keys: list, mode: str) -> tuple[list, dict]:
    """Correspondance avec normalisation : traduit les identifiants reçus dans le format de la base d'arrivée.

    Les valeurs de la clé d'arrivée sont lues dans la base (lecture seule), indexées par leur forme normalisée,
    puis chaque identifiant reçu est remplacé par la ou les valeurs réelles de même forme. Le LLM n'intervient
    pas : la traduction est faite par le code, comme la transmission des identifiants."""
    values = get_adapter(source).key_values(side["container"], side["key"], MAX_TRANSLATION_VALUES)
    index: dict[str, list] = {}
    for v in values:
        norm = normalize_for_join(v, mode)
        if norm is not None:
            index.setdefault(norm, []).append(v)
    out, matched = [], 0
    for k in keys:
        found = index.get(normalize_for_join(k, mode))
        if found:
            matched += 1
            out.extend(found)
    out = list(dict.fromkeys(out))
    return out, {"mode": mode, "received": len(keys), "matched": matched, "sent": len(out),
                 "examples": [[str(k), str(index.get(normalize_for_join(k, mode), [None])[0])] for k in keys[:3]]}


def build_graph():
    workflow = StateGraph(DataTalkState)
    workflow.add_node("router", classifier_node)
    workflow.add_node("planner", join_planner_node)
    workflow.add_node("step", execute_step)
    workflow.add_node("result_merger", result_merger_node)
    workflow.add_node("catalog", catalog_node)

    workflow.add_edge(START, "router")
    workflow.add_conditional_edges("router", _route_after_router,
                                   {"single": "step", "multi": "planner", "failed": "result_merger",
                                    "catalog": "catalog"})
    workflow.add_conditional_edges("planner", _route_after_planner, {"plan_ok": "step", "no_plan": "result_merger"})
    workflow.add_conditional_edges("step", _route_after_step, {"next": "step", "stop": "result_merger"})
    workflow.add_edge("result_merger", END)
    workflow.add_edge("catalog", END)
    return workflow.compile()


graph = build_graph()


def run(question: str) -> dict[str, Any]:
    question = question.strip()
    if not question:
        raise ValueError("La question est vide.")
    if len(question) > MAX_QUESTION_CHARS:
        raise ValueError(f"La question est trop longue ({MAX_QUESTION_CHARS} caractères maximum).")
    return graph.invoke({"question": question, "steps": []})
