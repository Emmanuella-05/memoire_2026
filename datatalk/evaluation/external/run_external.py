"""Évaluation externe de DataTalk sur DAB et TEND (via l'API ; docker compose up -d).

    python evaluation/external/run_external.py dab            # 31 questions × 2 modes (correspondances humaines / automatiques)
    python evaluation/external/run_external.py dab --provider ollama --model qwen2.5:7b --label qwen2.5-7b --no-restore
    python evaluation/external/run_external.py restore --from ../sauvegardes/avant_DAB_xxx/data
    python evaluation/external/run_external.py measure       # taille des prompts de chaque jeu DAB (protection RAM)
    python evaluation/external/run_external.py tend           # échantillon de 110 questions (après tend_gold)
    python evaluation/external/run_external.py restore        # remet la démo Maison Nova

Chaque jeu de données est évalué ISOLÉMENT, comme dans les articles : toutes les sources sont retirées, seules
celles du jeu sont ajoutées. À la fin de dab / tend, la démo Maison Nova est remise en place.
Résultats : evaluation/results/external/*.jsonl. Bibliothèque standard uniquement.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

API = "http://localhost:8000"
HERE = Path(__file__).resolve().parent
DATATALK = HERE.parents[1]
RESEARCH = DATATALK.parent / "datasets_recherche"
DAB = RESEARCH / "DataAgentBench"
OUT = DATATALK / "evaluation" / "results" / "external"
PG = "postgresql://datatalk_ro:datatalk_ro@postgres:5432/"
MONGO = "mongodb://mongo:27017"

# Sources de chaque jeu DAB (noms repris de db_config.yaml) et correspondances qu'un humain confirmerait
# après lecture de db_description.txt. Aucune clé commune exploitable pour civic_unstructured et krama
# (projets cités dans du texte libre ; codes de formats différents ; documents MongoDB en texte brut).
DAB_SETS = {
    "bookreview": {
        "sources": [("books_database", "postgres", PG + "bookreview_db"),
                    ("review_database", "sqlite", "query_bookreview/query_dataset/review_query.db")],
        # bookid_12 ↔ purchaseid_12 : même livre, préfixes différents -> valeurs rapprochées par leurs chiffres
        "human": [("book", ("books_database", "books_info", "book_id"), ("review_database", "review", "purchase_id"),
                   "digits")],
    },
    "googlelocal": {
        "sources": [("business_database", "postgres", PG + "googlelocal_db"),
                    ("review_database", "sqlite", "query_googlelocal/query_dataset/review_query.db")],
        "human": [("business", ("business_database", "business_description", "gmap_id"),
                   ("review_database", "review", "gmap_id"))],
    },
    "agnews": {
        "sources": [("articles_database", "mongodb", "articles_db"),
                    ("metadata_database", "sqlite", "query_agnews/query_dataset/metadata.db")],
        "human": [("article", ("articles_database", "articles", "article_id"),
                   ("metadata_database", "article_metadata", "article_id"))],
    },
    "civic_unstructured": {
        "sources": [("civic_docs_database", "mongodb", "civic_db"),
                    ("funding_database", "sqlite", "query_civic_unstructured/query_dataset/funding.db")],
        "human": [],
    },
    "krama": {
        "sources": [("domain_docs", "mongodb", "domain_docs_db"),
                    ("geo_database", "sqlite", "query_krama/query_dataset/us_geo.db"),
                    ("domain_assets", "sqlite", "query_krama/query_dataset/domain_assets.db")],
        "human": [],
    },
}


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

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


def upload(path: str, fields: dict[str, str], file: Path) -> tuple[int, dict]:
    """POST multipart/form-data (fichier SQLite ou règles métier)."""
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file.name}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n".encode() + file.read_bytes() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(API + path, data=b"".join(parts), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode() or "{}")


def clear_sources() -> None:
    _, data = call("GET", "/sources")
    for s in data.get("sources", []):
        call("DELETE", f"/sources/{s['id']}")
    call("PUT", "/mappings", {"mappings": []})


def add_source(name: str, kind: str, target: str) -> str:
    if kind == "sqlite":
        code, data = upload("/sources/upload", {"kind": "sqlite", "name": name}, DAB / target)
    elif kind == "postgres":
        code, data = call("POST", "/sources", {"kind": "postgres", "name": name, "url": target})
    else:
        code, data = call("POST", "/sources", {"kind": "mongodb", "name": name, "uri": MONGO, "database": target})
    if code != 200:
        raise SystemExit(f"Source {name} : HTTP {code} {data}")
    return data["source"]["id"]


ARGS: dict[str, Any] = {"provider": "claude", "model": None, "label": None, "restore": True, "from": None,
                        "modes": ("humain", "automatique")}
QUOTA_STOP = 3   # pannes LLM consécutives (quota du jour épuisé) avant d'interrompre le passage
RETRY_STATUSES = {0, 502, 503, 504}   # pannes d'infrastructure : refaites à la reprise


def set_provider() -> None:
    body = {"provider": ARGS["provider"]}
    if ARGS["provider"] in ("mistral", "groq"):
        body[f"{ARGS['provider']}_model"] = ARGS["model"]
    elif ARGS["provider"] == "ollama_cloud":
        body["ollama_cloud_model"] = ARGS["model"]
    else:
        body["ollama_model"] = ARGS["model"]
    code, data = call("PUT", "/llm/settings", body)
    if code != 200:
        raise SystemExit(f"Choix du modèle impossible : {data}")


def ask(question: str) -> tuple[int, dict, float]:
    started = time.perf_counter()
    code, resp = call("POST", "/query", {"question": question}, timeout=3600)   # attentes de quota incluses
    return code, resp, round(time.perf_counter() - started, 2)


def restore_backup(backup: Path) -> None:
    """Remet EXACTEMENT le dossier data/ sauvegardé (sources, correspondances, règles, réglages), puis redémarre."""
    import shutil
    if not (backup / "sources.json").exists():
        raise SystemExit(f"Sauvegarde invalide : {backup}")
    data = DATATALK / "data"
    for child in data.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    for child in backup.iterdir():
        (shutil.copytree if child.is_dir() else shutil.copy2)(child, data / child.name)
    subprocess.run(["docker", "compose", "restart", "backend"], cwd=DATATALK, check=True, capture_output=True)
    for _ in range(120):
        time.sleep(3)
        try:
            code, ws = call("GET", "/sources", timeout=10)
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            continue
        if code == 200:
            print("Sauvegarde remise en place :", [x["id"] for x in ws.get("sources", [])])
            return
    print("ATTENTION : le backend ne répond pas après la restauration ; voir l'interface.")


def restore_demo() -> None:
    """Retire les sources d'évaluation et redémarre le backend : la démo Maison Nova est réenregistrée."""
    if ARGS["from"]:
        restore_backup(Path(str(ARGS["from"])))
        return
    clear_sources()
    upload("/upload/business-rules", {}, DATATALK / "dataset_ecommerce" / "regles_metier.txt")
    subprocess.run(["docker", "compose", "restart", "backend"], cwd=DATATALK, check=True, capture_output=True)
    for _ in range(120):
        time.sleep(3)
        try:
            code, ws = call("GET", "/workspace", timeout=10)
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            continue
        if code == 200 and not ws["bootstrap"]["running"] and len(ws["ready_sources"]) == 4:
            print("Démo Maison Nova remise en place :", ws["ready_sources"])
            return
    print("ATTENTION : la démo Maison Nova ne s'est pas remise en place ; voir l'interface.")


# ---------------------------------------------------------------------------
# DAB
# ---------------------------------------------------------------------------

def run_dab() -> None:
    set_provider()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / (f"dab-{ARGS['label']}.jsonl" if ARGS["label"] else "dab.jsonl")
    # Point de reprise : on garde les réponses déjà obtenues (sauf pannes du LLM) et on ne refait que le reste.
    kept = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("http_status") not in RETRY_STATUSES:
                kept.append(record)
    done = {(r["dataset"], r["query"], r["mode"]) for r in kept}
    if done:
        print(f"Reprise : {len(done)} réponses déjà obtenues.", flush=True)
    out = path.open("w", encoding="utf-8")
    for record in kept:
        out.write(json.dumps(record, ensure_ascii=False) + "\n")
    out.flush()
    failures = 0
    for dataset, spec in DAB_SETS.items():
        questions = sorted((DAB / f"query_{dataset}").glob("query*/query.json"), key=lambda p: int(p.parent.name[5:]))
        for mode in ARGS["modes"]:
            if all((dataset, q.parent.name, mode) in done for q in questions):
                continue
            clear_sources()
            ids = {name: add_source(name, kind, target) for name, kind, target in spec["sources"]}
            upload("/upload/business-rules", {}, DAB / f"query_{dataset}" / "db_description.txt")
            _, current = call("GET", "/mappings")
            if mode == "humain":
                mappings = [{"entity": h[0], "left": {"source": ids[h[1][0]], "container": h[1][1], "key": h[1][2]},
                             "right": {"source": ids[h[2][0]], "container": h[2][1], "key": h[2][2]},
                             "status": "confirmed", "source": "manual", **({"normalize": h[3]} if len(h) > 3 else {})}
                            for h in spec["human"]]
            else:   # toutes les propositions de la détection, confirmées sans vérification
                mappings = [{**m, "status": "confirmed"} for m in current["mappings"]]
            code, saved = call("PUT", "/mappings", {"mappings": mappings})
            if code != 200:
                raise SystemExit(f"{dataset}/{mode} : correspondances refusées {saved}")
            print(f"== {dataset} [{mode}] : {len(ids)} sources, {len(mappings)} correspondance(s) "
                  f"({len(current['mappings'])} proposée(s) par la détection)", flush=True)
            set_provider()   # réglages LLM conservés même si le backend a redémarré
            for qfile in questions:
                if (dataset, qfile.parent.name, mode) in done:
                    continue
                question = json.loads(qfile.read_text(encoding="utf-8"))
                code, resp, wall = ask(question)
                out.write(json.dumps({"dataset": dataset, "query": qfile.parent.name, "mode": mode,
                                      "label": ARGS["label"], "model": ARGS["model"] or ARGS["provider"],
                                      "question": question, "http_status": code, "wall_seconds": wall,
                                      "suggested_mappings": current["mappings"], "used_mappings": mappings,
                                      "response": resp}, ensure_ascii=False) + "\n")
                out.flush()
                print(f"   {qfile.parent.name:<8} HTTP {code} · {resp.get('status', '?')} · {wall} s", flush=True)
                failures = failures + 1 if code in RETRY_STATUSES else 0
                if failures >= QUOTA_STOP:
                    print(f"ARRÊT DU PASSAGE : {failures} pannes du LLM de suite (quota du jour probablement épuisé) : "
                          f"{str(resp.get('detail'))[:200]}", flush=True)
                    out.close()
                    return
    out.close()


def measure_dab() -> None:
    """Pour chaque jeu DAB : sources ajoutées, puis taille du prompt du planificateur (en tokens estimés)."""
    for dataset, spec in DAB_SETS.items():
        clear_sources()
        for name, kind, target in spec["sources"]:
            add_source(name, kind, target)
        upload("/upload/business-rules", {}, DAB / f"query_{dataset}" / "db_description.txt")
        out = subprocess.run(
            ["docker", "compose", "exec", "-T", "backend", "python", "-c",
             "from backend.sources.registry import ready_sources\n"
             "from backend.tools.schema_tools import catalog_summary\n"
             "from backend.tools.rag_tools import context\n"
             "from backend.agents.join_planner import SYSTEM_PROMPT\n"
             "from backend.llm import _ollama_ctx\n"
             "r=ready_sources(); p=catalog_summary(r, detailed=True)+(context('question') or '')+'x'*1500\n"
             "print(len(r), (len(p)+len(SYSTEM_PROMPT))//3, _ollama_ctx(SYSTEM_PROMPT, p, 700))"],
            cwd=DATATALK, capture_output=True, text=True)
        n, tokens, ctx = (out.stdout.strip().splitlines() or ["? ? ?"])[-1].split()
        print(f"{dataset:<20} sources={n}  prompt planificateur ≈ {tokens} tokens  -> num_ctx {ctx}", flush=True)


# ---------------------------------------------------------------------------
# TEND
# ---------------------------------------------------------------------------

def run_tend() -> None:
    gold_file = DATATALK / "data" / "external" / "tend_gold.json"
    items = json.loads(gold_file.read_text(encoding="utf-8"))
    set_provider()
    OUT.mkdir(parents=True, exist_ok=True)
    out = (OUT / "tend.jsonl").open("w", encoding="utf-8")
    for db_id in sorted({i["db_id"] for i in items}):
        clear_sources()
        add_source(db_id, "mongodb", f"tend_{db_id}")
        print(f"== {db_id}", flush=True)
        for item in [i for i in items if i["db_id"] == db_id]:
            code, resp, wall = ask(item["NLQ"])
            out.write(json.dumps({"db_id": db_id, "record_id": item["record_id"], "question": item["NLQ"],
                                  "http_status": code, "wall_seconds": wall, "response": resp},
                                 ensure_ascii=False) + "\n")
            out.flush()
            print(f"   {item['record_id']:>6} HTTP {code} · {resp.get('status', '?')} · {wall} s", flush=True)
    out.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("command", nargs="?", default="")
    parser.add_argument("--provider", default="claude")
    parser.add_argument("--model")
    parser.add_argument("--label")
    parser.add_argument("--no-restore", action="store_true", help="ne remet pas l'état initial à la fin")
    parser.add_argument("--from", dest="from_", help="dossier data/ sauvegardé à remettre à la fin")
    parser.add_argument("--modes", default="humain,automatique", help="modes DAB, séparés par des virgules")
    cli = parser.parse_args()
    ARGS.update(provider=cli.provider, model=cli.model, label=cli.label, restore=not cli.no_restore,
                modes=tuple(m.strip() for m in cli.modes.split(",") if m.strip()), **{"from": cli.from_})
    command = cli.command
    try:
        if command == "measure":
            measure_dab()
        elif command == "dab":
            run_dab()
        elif command == "tend":
            run_tend()
        elif command not in ("restore",):
            raise SystemExit(__doc__)
    finally:
        if command == "restore" or (command in ("dab", "tend", "measure") and ARGS["restore"]):
            restore_demo()
