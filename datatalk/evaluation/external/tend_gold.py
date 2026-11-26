"""TEND : tire l'échantillon (10 questions par base, graine fixe) et calcule les résultats de référence.

    docker compose exec -T backend python -m evaluation.external.tend_gold

À lancer DANS le conteneur backend (pymongo, convertisseur de DataTalk). Les requêtes de référence de TEND
(chaînes « db.coll.aggregate([...]) ») ne sont JAMAIS évaluées comme du JavaScript : elles sont décodées par
l'analyseur de DataTalk (tools/mongo_normalizer.py), contrôlées (aucun opérateur d'écriture), puis exécutées
avec pymongo sur la base « tend_<db_id> ».

Sortie : /app/data/external/tend_gold.json  (= datatalk/data/external/tend_gold.json sur le PC)
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from pathlib import Path

from pymongo import MongoClient

from backend.sources.adapters import _clean_doc
from backend.tools.mongo_normalizer import normalize_mongo_output
from backend.tools.mongo_tools import _to_bson, pipeline_rejection_reason

TEND = Path("/app/research/TEND/TEND.json")
OUT = Path("/app/data/external/tend_gold.json")
PER_DB = 10
SEED = 2026
MAX_ROWS = 5000


def sample() -> list[dict]:
    records = json.loads(TEND.read_text(encoding="utf-8"))
    by_db: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_db[r["db_id"]].append(r)
    rng = random.Random(SEED)
    chosen = []
    for db_id in sorted(by_db):
        pool = sorted(by_db[db_id], key=lambda r: str(r["record_id"]))
        chosen += rng.sample(pool, PER_DB)
    return chosen


def main() -> None:
    client = MongoClient("mongodb://mongo:27017", serverSelectionTimeoutMS=5000)
    out = []
    for rec in sample():
        db = client[f"tend_{rec['db_id']}"]
        colls = db.list_collection_names()
        item = {k: rec[k] for k in ("record_id", "db_id", "NLQ", "NLQ_colloquial", "MQL")}
        try:
            coll, pipeline = normalize_mongo_output(rec["MQL"], colls, None, None, extended_json=True)
            reason = pipeline_rejection_reason(pipeline, colls)
            if reason:
                raise ValueError(reason)
            rows = list(db[coll].aggregate(_to_bson(pipeline), maxTimeMS=300_000, allowDiskUse=True))
            if len(rows) > MAX_ROWS:
                raise ValueError(f"{len(rows)} lignes : référence trop volumineuse")
            item.update(gold=[_clean_doc(r) for r in rows], gold_error=None)
        except Exception as exc:   # référence inutilisable : la question est exclue (et comptée comme telle)
            item.update(gold=None, gold_error=f"{type(exc).__name__}: {exc}"[:300])
        out.append(item)
        print(f"{rec['db_id']:<25} {rec['record_id']:>6} "
              f"{'ERREUR ' + item['gold_error'][:80] if item['gold_error'] else str(len(item['gold'])) + ' lignes'}",
              flush=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(out, ensure_ascii=False, default=str, indent=1), encoding="utf-8")
    print(f"{sum(1 for i in out if i['gold'] is not None)}/{len(out)} références calculées -> {OUT}")


if __name__ == "__main__":
    main()
