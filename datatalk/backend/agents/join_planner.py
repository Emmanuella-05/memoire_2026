"""Agent planificateur : s'exécute quand le routeur a choisi PLUSIEURS sources.

Il DÉCOMPOSE la question en une chaîne de 2 à 4 étapes dépendantes, chacune
traitée par UNE source :
  - chaque étape (sauf la dernière) applique ses conditions et transmet les
    identifiants des entités retenues (clé d'une correspondance CONFIRMÉE) ;
  - l'étape suivante ne travaille que sur ces identifiants (injectés par le code,
    voir tools/hybrid_tools.py), applique ses propres conditions, et ainsi de suite ;
  - la dernière étape répond à la question (liste, comptage, agrégation...).

Le code vérifie le plan : sources connues, et deux étapes consécutives reliées par
une correspondance confirmée. Sinon, on redemande une fois au modèle en lui disant
ce qui ne va pas ; si l'échec persiste, aucune requête n'est lancée (join_error).
"""

from __future__ import annotations

import re
from collections import deque
from typing import Any

from ..llm import claude_json
from ..sources.registry import get_source, ready_sources
from ..tools.catalog_tools import describe_mapping, load_all_mappings, load_mappings, mapping_is_valid
from ..tools.rag_tools import context as rag_context
from ..tools.schema_tools import catalog_summary

MAX_STEPS = 4
PLAN_FAILED = ("Je n'ai pas réussi à découper cette question en étapes reliées entre les bases. Reformulez-la "
               "plus précisément (quelles données, sur quelles bases), ou utilisez un modèle plus puissant : les "
               "petits modèles locaux planifient mal les questions sur plusieurs bases. Le détail est dans la "
               "traçabilité.")
MAX_SUBQUESTION_CHARS = 600

SYSTEM_PROMPT = """Tu es le planificateur multi-bases de DataTalk.
La question a besoin de PLUSIEURS sources de données (SQLite, PostgreSQL, MySQL, MongoDB).
On te donne le schéma de chaque source (avec les valeurs exactes des colonnes
catégorielles), la liste numérotée des correspondances (clé commune entre une table
ou collection d'une source et une table ou collection d'une autre source) et la question.

Décompose la question en une CHAÎNE de 2 à 4 étapes dépendantes, chacune traitée
par UNE seule source :
- l'étape 1 est la source qui porte les CONDITIONS les plus restrictives (ex. « tickets
  de telle catégorie », « clients de telle ville ») ; elle sélectionne les entités concernées ;
- chaque étape transmet à la suivante les identifiants des entités retenues, par une
  correspondance (« link » = numéro de la correspondance qui relie la source de cette
  étape à la source de l'étape suivante) ; les identifiants sont transmis AUTOMATIQUEMENT :
  ne les mentionne jamais et n'écris aucun identifiant ;
- chaque étape suivante ne travaille que sur ces entités et ajoute ses propres conditions ;
- la DERNIÈRE étape répond à la question (liste, comptage, agrégation...) ; elle n'a pas de « link ».

Règles pour chaque sous-question :
- autonome et complète ; elle ne parle que des tables/collections/colonnes de SA source ;
- elle reprend les valeurs exactes de la question, orthographiées comme dans le schéma ;
- une étape intermédiaire demande les identifiants (la clé de la correspondance suivante) ;
  n'écris pas « distincts » : les doublons sont éliminés automatiquement ;
- applique les règles métier fournies et écris-les dans la sous-question concernée
  (ex. « chiffre d'affaires hors commandes annulées »).

Exemple (2 étapes). Correspondance 1 : client : crm.clients(client_id) ↔ sav.incidents(client_id).
Question : « Combien de clients par ville ont signalé un colis perdu ? »
{"steps": [
  {"source": "sav", "question": "Identifiants (client_id) des clients ayant au moins un incident de type perdu", "link": 1},
  {"source": "crm", "question": "Nombre de clients par ville, du plus grand au plus petit"}]}

Exemple (3 étapes). Correspondances : 1 : commande : ventes.commandes(commande_id) ↔ logistique.retours(commande_id) ;
2 : produit : logistique.retours(produit_id) ↔ catalogue.produits(produit_id).
Question : « Combien de produits par catégorie ont été retournés cassés par des clients lyonnais ? »
{"steps": [
  {"source": "ventes", "question": "Identifiants (commande_id) des commandes passées par des clients de Lyon", "link": 1},
  {"source": "logistique", "question": "Identifiants (produit_id) des produits retournés pour le motif casse", "link": 2},
  {"source": "catalogue", "question": "Nombre de produits par catégorie, du plus grand au plus petit"}]}

MODE COMBINAISON. La chaîne ci-dessus FILTRE une base selon une autre. Si la réponse doit au
contraire RÉUNIR DES VALEURS venant de plusieurs bases (une mesure d'une base regroupée ou comparée
selon un attribut d'une autre base), ajoute au JSON un champ "combine" qui décrit le calcul final.
Dans ce mode :
- chaque étape renvoie la clé de liaison ET les valeurs utiles au calcul, de préférence agrégées
  par entité (« nombre de tickets par client_id », « niveau de fidélité de chaque client_id ») ;
- aucune étape ne fait le calcul final : le code réunit les résultats puis applique "combine" ;
- si le calcul final est une MOYENNE, l'étape qui porte la mesure renvoie la SOMME et le NOMBRE par entité
  (jamais une moyenne par entité) : la moyenne finale est alors somme totale / nombre total.
Exemple. Correspondance 1 : client : sav.tickets(client_id) ↔ crm.clients(client_id).
Question : « Combien de tickets SAV y a-t-il pour chaque niveau de fidélité ? »
{"steps": [
  {"source": "sav", "question": "Nombre de tickets SAV par client (client_id, nombre de tickets)", "link": 1},
  {"source": "crm", "question": "Niveau de fidélité de chaque client (client_id, niveau)"}],
 "combine": "Somme du nombre de tickets par niveau de fidélité, du plus grand au plus petit"}
N'utilise "combine" que si c'est nécessaire : une question qui filtre seulement n'en a pas besoin.

Réponds STRICTEMENT avec un JSON de la forme :
{"steps": [{"source": "<id>", "question": "<sous-question>", "link": <numéro>}, ..., {"source": "<id>", "question": "<sous-question>"}],
 "combine": "<calcul final, seulement en mode combinaison>"}
Aucun texte hors de ce JSON."""


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()[:MAX_SUBQUESTION_CHARS]
    return None


def _side_for(mapping: dict[str, Any], source_id: str) -> dict[str, str] | None:
    for name in ("left", "right"):
        if mapping[name]["source"] == source_id:
            return {"container": mapping[name]["container"], "key": mapping[name]["key"]}
    return None


def _connected(sources: list[str], mappings: list[dict[str, Any]]) -> bool:
    """Les sources choisies sont-elles reliées entre elles par des correspondances (directement ou non) ?"""
    graph: dict[str, set[str]] = {}
    for m in mappings:
        a, b = m["left"]["source"], m["right"]["source"]
        graph.setdefault(a, set()).add(b)
        graph.setdefault(b, set()).add(a)
    seen, queue = {sources[0]}, deque([sources[0]])
    while queue:
        for nxt in graph.get(queue.popleft(), ()):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    return all(s in seen for s in sources)


def _unconfirmed_hint(sources: list[str]) -> str:
    """Correspondances proposées (non confirmées) entre les sources choisies, à confirmer."""
    pending = [m for m in load_all_mappings()
               if mapping_is_valid(m) and m.get("status") == "suggested"
               and m["left"]["source"] in sources and m["right"]["source"] in sources]
    if not pending:
        return (" Aucune correspondance n'est proposée entre ces bases : ajoutez-en une à la main "
                "(section Correspondances).")
    listed = " ; ".join(describe_mapping(m) for m in pending[:5])
    return f" Correspondances proposées, à confirmer si elles sont justes : {listed}."


def _words(text: str | None) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9_]+", (text or "").lower()) if len(w) > 2}


def _best_by_columns(candidates: list[dict[str, Any]], step: dict[str, Any], nxt: dict[str, Any]) -> dict[str, Any] | None:
    """Plusieurs correspondances possibles entre deux bases : on garde celle dont les tables / collections ont le
    plus de colonnes (ou un nom) citées dans les deux sous-questions, si elle est la seule en tête."""
    words = _words(step.get("question")) | _words(nxt.get("question"))
    scores = []
    for m in candidates:
        score = 0
        for side in (m["left"], m["right"]):
            try:
                container = next((c for c in get_source(side["source"]).containers()
                                  if c.get("name") == side["container"]), {})
            except Exception:
                container = {}
            cols = {str(f.get("name", "")).lower() for f in (container.get("columns") or container.get("fields") or [])}
            score += len((cols - {side["key"].lower()}) & words)
            score += 2 if _words(side["container"].replace("_", " ")) & words else 0
        scores.append(score)
    best = max(scores, default=0)
    return candidates[scores.index(best)] if best > 0 and scores.count(best) == 1 else None


def _interpret(parsed: dict[str, Any], mappings: list[dict[str, Any]], known: set[str]) -> tuple[list[dict], list[str]]:
    """Extrait et VÉRIFIE la chaîne d'étapes ; retourne (étapes, problèmes)."""
    problems: list[str] = []
    raw = parsed.get("steps")
    if not isinstance(raw, list) or not raw:
        return [], ["champ « steps » absent ou vide"]
    if len(raw) > MAX_STEPS:
        problems.append(f"{len(raw)} étapes : {MAX_STEPS} au maximum")
    steps: list[dict[str, Any]] = []
    for i, item in enumerate(raw[:MAX_STEPS], start=1):
        if not isinstance(item, dict):
            problems.append(f"étape {i} : objet attendu")
            continue
        source = item.get("source")
        source = next((k for k in known if isinstance(source, str) and k.lower() == source.strip().lower()), None)
        question = _text(item.get("question"))
        if not source:
            problems.append(f"étape {i} : source inconnue ({item.get('source')!r}) ; sources valides : {', '.join(sorted(known))}")
        if not question:
            problems.append(f"étape {i} : « question » manquante")
        steps.append({"source": source, "question": question, "link": item.get("link"), "in": None, "out": None})
    for i, step in enumerate(steps[:-1], start=1):
        nxt = steps[i]
        if not step["source"] or not nxt["source"]:
            continue
        try:
            number: int | None = int(step["link"])
        except (TypeError, ValueError):
            number = None
        mapping = mappings[number - 1] if number and 1 <= number <= len(mappings) else None
        if not mapping or not (_side_for(mapping, step["source"]) and _side_for(mapping, nxt["source"])):
            # Numéro absent ou erroné (fréquent avec un petit modèle) : on retrouve la correspondance quand il
            # n'y a pas d'ambiguïté — une seule relie ces deux bases, ou une seule utilise la clé nommée dans
            # la sous-question de l'étape (« Identifiants (product_id) des produits… »).
            between = [m for m in mappings if _side_for(m, step["source"]) and _side_for(m, nxt["source"])]
            named = [m for m in between if _side_for(m, step["source"])["key"] in (step["question"] or "")]
            by_columns = _best_by_columns(between, step, nxt)
            if len(between) == 1:
                mapping = between[0]
            elif len(named) == 1:
                mapping = named[0]
            elif by_columns:
                mapping = by_columns
            else:
                label = f"n°{number}" if number else "(numéro absent)"
                choices = "; ".join(f"n°{mappings.index(m) + 1} = {describe_mapping(m)}" for m in between)
                problems.append(f"étape {i} : la correspondance {label} ne relie pas « {step['source']} » à "
                                f"« {nxt['source']} »" + (f" ; choisis parmi : {choices}" if between
                                                          else " (aucune correspondance confirmée entre elles)"))
                continue
            step["link_repaired"] = True
        out_side, in_side = _side_for(mapping, step["source"]), _side_for(mapping, nxt["source"])
        step["out"], nxt["in"] = out_side, in_side
        step["mapping"] = describe_mapping(mapping)
        step["normalize"] = mapping.get("normalize")
    return steps, problems


def plan_chain(question: str, sources: list[str]) -> tuple[dict[str, Any] | None, str | None]:
    """Retourne (plan, None) si la chaîne est établie et vérifiée, sinon (None, explication)."""
    ready = ready_sources()
    active = {s.id for s in ready}
    # seules les correspondances CONFIRMÉES, entre deux sources ACTIVES, relient deux bases
    mappings = [m for m in load_mappings() if m["left"]["source"] in active and m["right"]["source"] in active]
    names = ", ".join(f"« {get_source(s).name} »" for s in sources)
    if not mappings or not _connected(sources, mappings):
        return None, (f"Cette question a besoin de plusieurs bases ({names}), mais aucune correspondance confirmée "
                      "ne permet de les relier." + _unconfirmed_hint(sources))

    known = active
    listing = "\n".join(f"{i}. {describe_mapping(m)}" for i, m in enumerate(mappings, start=1))
    prompt = (
        f"Sources :\n\n{catalog_summary(ready, detailed=True)}\n\n"
        f"Sources probablement utiles (choix du routeur) : {', '.join(sources)}\n\n"
        f"Correspondances confirmées :\n{listing}\n\n"
        f"Règles métier :\n{rag_context(question) or 'Aucune.'}\n\n"
        f"Question : {question}"
    )
    current, problems, parsed = prompt, ["aucune réponse exploitable"], {}
    for _ in range(2):   # un nouvel essai, en disant au modèle ce qui n'allait pas
        try:
            parsed = claude_json(current, system=SYSTEM_PROMPT, max_tokens=700)
        except ValueError as exc:   # JSON illisible (une panne du LLM, elle, remonte : LLMError)
            problems = [f"réponse illisible ({exc})"]
        else:
            steps, problems = _interpret(parsed, mappings, known)
            if not problems:
                combine = _text(parsed.get("combine")) if len(steps) > 1 else None
                return {"steps": steps, "decomposed": len(steps) > 1, "combine": combine}, None
        current = (f"{prompt}\n\nTa réponse précédente était inutilisable : {'; '.join(problems)}. "
                   "Réponds avec le JSON complet demandé, sans autre texte.")
    detail = "; ".join(problems) + f". Réponse du planificateur : {str(parsed)[:500]}"
    return None, PLAN_FAILED + f"\n\n<!--detail-->{detail}"


def join_planner_node(state: dict[str, Any]) -> dict[str, Any]:
    """Nœud LangGraph : écrit plan, ou join_error si la chaîne ne peut pas être établie."""
    plan, error = plan_chain(state["question"], state["route"]["sources"])
    detail = None
    if error and "<!--detail-->" in error:
        error, detail = error.split("\n\n<!--detail-->", 1)
    return {"plan": plan, "join_error": error, "join_detail": detail}
