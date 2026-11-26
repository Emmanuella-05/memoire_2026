"""Métriques de l'évaluation externe (DAB, TEND) et rapport evaluation/RAPPORT_EXTERNE.md.

    python evaluation/external/metrics_external.py

DAB  : pass@1 avec le validate.py OFFICIEL de chaque question (relu : il n'importe que `re` et `fractions`),
       appliqué à la réponse rédigée (comme dans l'article) ; et, en complément, à la réponse + les données
       affichées (DataTalk montre aussi un tableau à l'utilisateur).
TEND : EX souple et strict (mêmes définitions que evaluation/metrics.py) entre le résultat final de DataTalk et
       le résultat de la requête de référence de TEND. L'EX souple tolère des colonnes en plus, comme l'EXC
       (« column-tolerant execution accuracy ») de l'article.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVAL = HERE.parent
sys.path.insert(0, str(EVAL))
from metrics import execution_match, mcnemar_exact, pct  # noqa: E402

DATATALK = EVAL.parent
DAB = DATATALK.parent / "datasets_recherche" / "DataAgentBench"
RESULTS = EVAL / "results" / "external"


def _validator(dataset: str, query: str):
    path = DAB / f"query_{dataset}" / query / "validate.py"
    spec = importlib.util.spec_from_file_location(f"dab_{dataset}_{query}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.validate


def _data_text(resp: dict) -> str:
    return "\n".join(" | ".join(str(v) for v in row.values()) for row in (resp.get("data") or [])[:200])


def _failure_kind(resp: dict, http: int) -> str:
    """Où la chaîne s'est arrêtée (pour l'analyse des échecs)."""
    if http != 200:
        return f"HTTP {http}"
    status = resp.get("status")
    ex = resp.get("execution") or {}
    if status == "ok":
        return "réponse fausse" if True else ""
    if ex.get("plan_error"):
        return "plan impossible (bases non reliées)"
    steps = ex.get("steps") or []
    if any(s.get("error") for s in steps):
        return "requête en échec après 3 tentatives"
    if status == "no_data":
        return "aucune donnée"
    return "autre erreur"


def dab() -> tuple[list[str], dict]:
    rows = [json.loads(l) for l in (RESULTS / "dab.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        validate = _validator(r["dataset"], r["query"])
        resp = r["response"] or {}
        answer = resp.get("answer") or resp.get("detail") or ""
        r["pass"] = bool(validate(answer)[0])
        r["pass_with_data"] = bool(validate(answer + "\n" + _data_text(resp))[0])
        r["failure"] = None if r["pass"] else _failure_kind(resp, r["http_status"])
        r["sources_used"] = len({s["source"] for s in (resp.get("execution") or {}).get("steps", []) if s.get("executed")})
    L = ["## DAB — Data Agent Benchmark (questions sur plusieurs bases)", "",
         "31 questions (5 jeux sur 17 : ceux sans DuckDB), une exécution par question et par mode (Claude). "
         "Les questions sont en anglais. Les descriptions officielles des bases (`db_description.txt`, sans les "
         "indices) sont fournies à DataTalk comme règles métier. Correction : `validate.py` officiel de DAB.", "",
         "- **mode humain** : correspondances confirmées comme le ferait un utilisateur après lecture des "
         "descriptions (aucune pour civic_unstructured et krama : pas de clé commune exploitable) ;",
         "- **mode automatique** : toutes les propositions de la détection automatique, confirmées sans vérification.", "",
         "| Jeu | Bases | Questions | humain | humain (réponse + données) | automatique | automatique (réponse + données) |",
         "|---|---|---|---|---|---|---|"]
    by = defaultdict(list)
    for r in rows:
        by[(r["dataset"], r["mode"])].append(r)
    datasets = list(dict.fromkeys(r["dataset"] for r in rows))
    engines = {"bookreview": "PostgreSQL + SQLite", "googlelocal": "PostgreSQL + SQLite", "agnews": "MongoDB + SQLite",
               "civic_unstructured": "MongoDB + SQLite", "krama": "MongoDB + 2 SQLite"}
    summary = {}
    for d in datasets:
        h, a = by[(d, "humain")], by[(d, "automatique")]
        L.append(f"| {d} | {engines.get(d, '')} | {len(h)} | {sum(x['pass'] for x in h)}/{len(h)} | "
                 f"{sum(x['pass_with_data'] for x in h)}/{len(h)} | {sum(x['pass'] for x in a)}/{len(a)} | "
                 f"{sum(x['pass_with_data'] for x in a)}/{len(a)} |")
    for mode in ("humain", "automatique"):
        sub = [r for r in rows if r["mode"] == mode]
        summary[mode] = {"n": len(sub), "pass": sum(r["pass"] for r in sub),
                         "pass_with_data": sum(r["pass_with_data"] for r in sub),
                         "multi_source_executed": sum(1 for r in sub if r["sources_used"] >= 2)}
    L.append(f"| **Total** | | {summary['humain']['n']} | **{pct(summary['humain']['pass'], summary['humain']['n'])}** | "
             f"{pct(summary['humain']['pass_with_data'], summary['humain']['n'])} | "
             f"**{pct(summary['automatique']['pass'], summary['automatique']['n'])}** | "
             f"{pct(summary['automatique']['pass_with_data'], summary['automatique']['n'])} |")
    L.append("")
    # macro-moyenne par jeu (comme l'article : moyenne par jeu puis sur les jeux)
    for mode in ("humain", "automatique"):
        per = [sum(x["pass"] for x in by[(d, mode)]) / len(by[(d, mode)]) for d in datasets if by[(d, mode)]]
        summary[mode]["macro"] = sum(per) / len(per) if per else 0.0
    L += [f"Moyenne par jeu (pondération de l'article) : humain **{100 * summary['humain']['macro']:.0f} %**, "
          f"automatique **{100 * summary['automatique']['macro']:.0f} %**. Pour situer : le meilleur agent de "
          "l'article obtient 57 % de pass@1 sur les 17 jeux (5 essais par question, mêmes validateurs) ; ce chiffre "
          "porte sur d'autres jeux en plus et n'est donc pas directement comparable.", ""]
    hm = {(r["dataset"], r["query"]): r["pass"] for r in rows if r["mode"] == "humain"}
    am = {(r["dataset"], r["query"]): r["pass"] for r in rows if r["mode"] == "automatique"}
    b = sum(1 for k in hm if hm[k] and not am.get(k))
    c = sum(1 for k in hm if am.get(k) and not hm[k])
    L += [f"Humain contre automatique (McNemar exact) : {b} réussies seulement en mode humain, {c} seulement en "
          f"mode automatique ; p = {mcnemar_exact(b, c):.3f}.", ""]
    L += ["### Pourquoi les questions échouent", "", "| Cause | humain | automatique |", "|---|---|---|"]
    causes = sorted({r["failure"] for r in rows if r["failure"]})
    for cause in causes:
        L.append(f"| {cause} | {sum(1 for r in rows if r['mode'] == 'humain' and r['failure'] == cause)} | "
                 f"{sum(1 for r in rows if r['mode'] == 'automatique' and r['failure'] == cause)} |")
    L += ["", "Propositions de la détection automatique, par jeu :", ""]
    for d in datasets:
        sugg = by[(d, "automatique")][0]["suggested_mappings"] if by[(d, "automatique")] else []
        listed = "; ".join(f"{m['left']['container']}.{m['left']['key']} ↔ {m['right']['container']}.{m['right']['key']} "
                           f"({m.get('confidence')})" for m in sugg) or "aucune"
        L.append(f"- **{d}** : {listed}")
    L += ["", "### Détail", "", "| Jeu | Question | Mode | Statut | Correct | Bases utilisées | Durée (s) |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r['dataset']} | {r['query']} | {r['mode']} | {(r['response'] or {}).get('status')} | "
                 f"{'✅' if r['pass'] else '❌'} | {r['sources_used']} | {r['wall_seconds']} |")
    L.append("")
    return L, summary


def tend() -> tuple[list[str], dict]:
    gold = {str(g["record_id"]): g for g in json.loads((DATATALK / "data" / "external" / "tend_gold.json").read_text())}
    rows = [json.loads(l) for l in (RESULTS / "tend.jsonl").read_text(encoding="utf-8").splitlines()]
    for r in rows:
        resp = r["response"] or {}
        g = gold[str(r["record_id"])]["gold"]
        ok = resp.get("status") == "ok" and g is not None
        strict, soft = execution_match(resp.get("data") or [], g) if ok else (False, False)
        if g == [] and resp.get("status") == "no_data":
            strict = soft = True            # la référence est vide et DataTalk le dit
        r["ex_strict"], r["ex_soft"] = strict, soft
        r["failure"] = None if soft else _failure_kind(resp, r["http_status"])
        steps = (resp.get("execution") or {}).get("steps") or []
        r["attempts"] = steps[0].get("attempts") if steps else None
    n = len(rows)
    summary = {"n": n, "ex_soft": sum(r["ex_soft"] for r in rows), "ex_strict": sum(r["ex_strict"] for r in rows),
               "first_try": sum(1 for r in rows if r["ex_soft"] and r["attempts"] == 1)}
    L = ["## TEND — questions MongoDB sur des documents complexes", "",
         f"Échantillon de {n} questions (10 par base × 11 bases, tirage à graine fixe 2026 dans les 1 210 de TEND), "
         "question formelle (`NLQ`), en anglais ; une source MongoDB par base. Référence : résultat de la requête "
         "MQL officielle, exécutée sur les mêmes données.", "",
         "| Métrique | Résultat |", "|---|---|",
         f"| **EX souple** (≈ EXC de l'article : colonnes en plus tolérées) | **{pct(summary['ex_soft'], n)}** |",
         f"| EX strict | {pct(summary['ex_strict'], n)} |",
         f"| Réussite au 1er essai | {pct(summary['first_try'], n)} |", "",
         "| Base | EX souple | EX strict |", "|---|---|---|"]
    for db in sorted({r["db_id"] for r in rows}):
        sub = [r for r in rows if r["db_id"] == db]
        L.append(f"| {db} | {sum(r['ex_soft'] for r in sub)}/{len(sub)} | {sum(r['ex_strict'] for r in sub)}/{len(sub)} |")
    L += ["", "### Pourquoi les questions échouent", "", "| Cause | Nombre |", "|---|---|"]
    for cause, k in Counter(r["failure"] for r in rows if r["failure"]).most_common():
        L.append(f"| {cause} | {k} |")
    durations = sorted(r["wall_seconds"] for r in rows)
    L += ["", f"Latence médiane : {durations[len(durations) // 2]:.1f} s.", ""]
    return L, summary


def main() -> None:
    L = ["# Évaluation externe de DataTalk : DAB et TEND", "",
         "Généré par `evaluation/external/metrics_external.py` à partir de `evaluation/results/external/`. "
         "Ces questions n'ont **jamais servi au développement** de DataTalk : elles corrigent le biais signalé dans "
         "`evaluation/RAPPORT.md`. Modèle : Claude (configuration par défaut), une exécution par question.", ""]
    summaries = {}
    if (RESULTS / "dab.jsonl").exists():
        part, summaries["dab"] = dab()
        L += part
    if (RESULTS / "tend.jsonl").exists():
        part, summaries["tend"] = tend()
        L += part
    L += ["## Références", "",
          "- Ma, R., Shankar, S. et al. (2026). *Can AI Agents Answer Your Data Questions? A Benchmark for Data Agents* "
          "(DAB). arXiv:2603.20576. https://github.com/ucbepic/DataAgentBench",
          "- Lu, J. et al. (2025). *Bridging the Gap: Enabling Natural Language Queries for NoSQL Databases through "
          "Text-to-NoSQL Translation* (TEND). arXiv:2502.11201. https://github.com/Jinwei-Lu/Text-to-NoSQL", ""]
    (EVAL / "RAPPORT_EXTERNE.md").write_text("\n".join(L), encoding="utf-8")
    (RESULTS / "metrics_external.json").write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summaries, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
