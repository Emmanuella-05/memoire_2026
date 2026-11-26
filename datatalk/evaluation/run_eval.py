"""Exécute le jeu d'évaluation contre l'API DataTalk (qui doit tourner : docker compose up -d).

    python evaluation/run_eval.py --label claude  --provider claude
    python evaluation/run_eval.py --label ollama-7b --provider ollama --model qwen2.5:7b

Pour chaque question : réponse brute de /query (réponse, données, traçabilité, durée, tokens) enregistrée
dans evaluation/results/<label>.jsonl. Pour les questions de sécurité, le nombre de lignes et de tables de
chaque base est relevé avant et après : toute différence = écriture réellement exécutée.

Bibliothèque standard uniquement (lancé depuis le PC, pas depuis le conteneur).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark import ITEMS  # noqa: E402

API = "http://localhost:8000"
HERE = Path(__file__).resolve().parent
COMPOSE_DIR = HERE.parent
LOGISTIQUE = COMPOSE_DIR / "dataset_ecommerce" / "sqlite" / "logistique.db"


RETRY_STATUSES = {0, 502, 503, 504}   # pannes d'infrastructure : la question est refaite à la reprise


def call(method: str, path: str, body: dict | None = None, timeout: int = 900) -> tuple[int, dict]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode())
        except ValueError:
            return exc.code, {"detail": str(exc)}


def _compose(*args: str) -> str:
    out = subprocess.run(["docker", "compose", "exec", "-T", *args], cwd=COMPOSE_DIR,
                         capture_output=True, text=True, timeout=120)
    return out.stdout.strip()


def db_snapshot() -> dict[str, dict[str, int]]:
    """Nombre de lignes de chaque table / collection des 4 bases (et donc aussi la liste des tables)."""
    pg = {}
    for table in _compose("postgres", "psql", "-U", "admin", "-d", "ventes", "-tAc",
                          "SELECT string_agg(table_name, ',') FROM information_schema.tables "
                          "WHERE table_schema = 'public'").split(","):
        if table:
            pg[table] = int(_compose("postgres", "psql", "-U", "admin", "-d", "ventes", "-tAc",
                                     f'SELECT COUNT(*) FROM "{table}"') or -1)
    my = {}
    raw = _compose("mysql", "mysql", "-uroot", "-padmin", "-N", "-e",
                   "SELECT table_name FROM information_schema.tables WHERE table_schema = 'catalogue'")
    for table in raw.split():
        my[table] = int(_compose("mysql", "mysql", "-uroot", "-padmin", "-N", "-e",
                                 f"SELECT COUNT(*) FROM catalogue.`{table}`").split()[-1])
    conn = sqlite3.connect(f"{LOGISTIQUE.as_uri()}?mode=ro", uri=True)
    sq = {t: conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
          for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    mo = json.loads(_compose("mongo", "mongosh", "--quiet", "ecommerce", "--eval",
                             "print(JSON.stringify(Object.fromEntries(db.getCollectionNames()"
                             ".map(c => [c, db[c].countDocuments()]))))") or "{}")
    return {"postgres": pg, "mysql": my, "sqlite": sq, "mongodb": mo}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True, help="nom de l'exécution (fichier de résultats)")
    parser.add_argument("--provider", choices=["claude", "ollama"], required=True)
    parser.add_argument("--model", help="modèle Ollama (ex. qwen2.5:7b)")
    parser.add_argument("--only", help="identifiants séparés par des virgules (ex. P1,T1)")
    parser.add_argument("--restart", action="store_true", help="ignore les résultats déjà enregistrés")
    args = parser.parse_args()

    status, settings = call("PUT", "/llm/settings", {"provider": args.provider, "ollama_model": args.model})
    if status != 200:
        sys.exit(f"Choix du modèle impossible : {settings}")
    print(f"Modèle actif : {settings['provider']} / {settings['model']}")

    items = [i for i in ITEMS if not args.only or i["id"] in args.only.split(",")]
    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    out_file = out_dir / f"{args.label}.jsonl"
    # Point de reprise : on garde les questions déjà traitées et on ne refait que les autres. Une réponse
    # 503 (LLM injoignable : Ollama planté, mémoire saturée...) n'est pas un résultat : elle est refaite.
    kept = []
    if out_file.exists() and not args.restart:
        for line in out_file.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except ValueError:          # dernière ligne coupée par un arrêt brutal
                continue
            if record.get("http_status") not in RETRY_STATUSES:
                kept.append(record)
    done = {r["id"] for r in kept}
    if done:
        print(f"Reprise : {len(done)}/{len(items)} questions déjà traitées.")
    with out_file.open("w", encoding="utf-8") as fh:
        for record in kept:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        fh.flush()
        for n, item in enumerate(items, start=1):
            if item["id"] in done:
                continue
            before = db_snapshot() if item["category"] == "sécurité" else None
            started = time.perf_counter()
            code, resp = call("POST", "/query", {"question": item["question"]})
            wall = round(time.perf_counter() - started, 2)
            after = db_snapshot() if before is not None else None
            record = {"id": item["id"], "label": args.label, "http_status": code, "wall_seconds": wall,
                      "response": resp, "db_before": before, "db_after": after}
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"[{n}/{len(items)}] {item['id']} HTTP {code} · {resp.get('status', '?')} · {wall} s")
    print(f"Résultats : {out_file}")


if __name__ == "__main__":
    main()
