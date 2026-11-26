"""FastAPI entrypoint for DataTalk.

Flux utilisateur :
  1. Sources de données : GET/POST /sources (serveur PostgreSQL, MySQL, MongoDB),
     POST /sources/upload (fichier SQLite ou export JSON MongoDB), DELETE /sources/{id}
     -> test de connexion, documentation automatique du schéma, correspondances proposées
  2. GET/PUT /mappings : confirmer, rejeter ou ajouter les correspondances entre bases
     (seules les correspondances confirmées servent à relier deux bases)
  3. POST /query : poser une question (une ou plusieurs bases)
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from typing import Any

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from .graph import run
from .llm import (
    LLMError,
    active_model,
    claude_generate,
    COMPAT_PROVIDERS,
    claude_model,
    compat_configured,
    compat_model,
    compat_models,
    get_usage,
    llm_status,
    ollama_base_url,
    ollama_cloud_configured,
    ollama_cloud_model,
    ollama_installed_models,
    ollama_model,
    open_chat,
    open_models_enabled,
    reset_usage,
    save_llm_settings,
)
from .sources.registry import SOURCES_DIR, get_source, list_sources, ready_sources, set_enabled
from .tools.catalog_tools import (
    BUSINESS_RULES_FILE,
    DATA_DIR,
    DataSourceUnavailable,
    load_all_mappings,
    load_json,
    mapping_is_trusted,
    save_business_rules,
)
from .tools.ingest_tools import (
    add_server_source,
    add_uploaded_mongo,
    add_uploaded_sqlite,
    analyze_workspace,
    bootstrap_state,
    delete_source,
    save_user_mappings,
    startup,
    summary,
)
from .tools.rag_tools import rag_document_count, reset_rag

logger = logging.getLogger("datatalk")

MAX_RESULT_ROWS = 200
MAX_SQLITE_BYTES = int(os.getenv("DATATALK_MAX_SQLITE_MB", "200")) * 1024 * 1024
MAX_JSON_BYTES = int(os.getenv("DATATALK_MAX_JSON_MB", "100")) * 1024 * 1024
MAX_RULES_BYTES = 2 * 1024 * 1024

app = FastAPI(title="DataTalk API", version="0.4.0")

_cors = os.getenv("DATATALK_CORS_ORIGINS") or os.getenv("FRONTEND_ORIGIN") or "*"
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in _cors.split(",") if origin.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Un seul ajout/analyse à la fois : évite que deux opérations simultanées
# s'écrasent ou laissent une documentation incohérente.
_ingest_lock = threading.Lock()


@app.on_event("startup")
def _startup() -> None:
    """Migration de l'ancien espace de travail, puis sources de démonstration (en arrière-plan)."""
    startup()


# ---------------------------------------------------------------------------
# Gestion d'erreurs : message clair, code HTTP adapté, jamais de trace brute
# ---------------------------------------------------------------------------

@app.exception_handler(LLMError)
async def _llm_error(_request, exc: LLMError) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": f"Service LLM indisponible : {exc}"})


@app.exception_handler(DataSourceUnavailable)
async def _source_error(_request, exc: DataSourceUnavailable) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def _unexpected_error(_request, exc: Exception) -> JSONResponse:
    error_id = uuid.uuid4().hex[:8]
    logger.exception("Erreur interne [%s]", error_id)
    return JSONResponse(
        status_code=500,
        content={"detail": f"Erreur interne (référence {error_id}). Consultez les journaux du serveur."},
    )


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1)


class SourceRequest(BaseModel):
    kind: str = Field(..., description="postgres, mysql ou mongodb")
    name: str = Field("", max_length=80)
    url: str | None = Field(None, max_length=2000, description="PostgreSQL / MySQL : URL de connexion")
    uri: str | None = Field(None, max_length=2000, description="MongoDB : URI mongodb://…")
    database: str | None = Field(None, max_length=63, description="MongoDB : nom de la base")


class QueryResponse(BaseModel):
    question: str
    sources: list[str] = []
    status: str = "ok"            # ok | no_data | error
    error: str | None = None
    answer: str | None = None
    data: list[dict[str, Any]] = []
    execution: dict[str, Any] = {}


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _safe_rag_count() -> int | None:
    try:
        return rag_document_count()
    except Exception:
        return None


def _workspace() -> dict[str, Any]:
    sources = list_sources()
    return {
        "data_dir": str(DATA_DIR),
        "sources": len(sources),
        "ready_sources": [s.id for s in ready_sources()],     # actives ET analysées
        "bootstrap": dict(bootstrap_state),
        **llm_status(),
        "business_rules": BUSINESS_RULES_FILE.exists(),
        "claude_configured": bool(os.getenv("CLAUDE_API_KEY")),
        "claude_model": claude_model(),
        "rag_documents": _safe_rag_count(),
    }


async def _read_limited(file: UploadFile, limit: int) -> bytes:
    """Lit un upload par blocs en refusant de dépasser `limit` octets."""
    chunks, size = [], 0
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise HTTPException(status_code=413, detail=f"Fichier trop volumineux (maximum {limit // (1024 * 1024)} Mo).")
        chunks.append(chunk)
    return b"".join(chunks)


def _with_usage(mappings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ajoute « usable » : la correspondance sert-elle à relier deux bases (confirmée) ?"""
    return [{**m, "usable": mapping_is_trusted(m)} for m in mappings]


def _summary_payload() -> dict[str, Any]:
    data = summary()
    return {**data, "mappings": _with_usage(data["mappings"]), "workspace": _workspace()}


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/workspace")
@app.get("/status")
def workspace() -> dict[str, Any]:
    return _workspace()


# ---------------------------------------------------------------------------
# Sources de données
# ---------------------------------------------------------------------------

@app.get("/sources")
def get_sources() -> dict[str, Any]:
    """Sources enregistrées (sans mot de passe) et correspondances."""
    return _summary_payload()


@app.post("/sources")
async def post_source(body: SourceRequest) -> dict[str, Any]:
    """Connecte un serveur existant, en lecture seule : PostgreSQL, MySQL ou MongoDB."""
    def _add() -> dict[str, Any]:
        with _ingest_lock:
            return add_server_source(body.kind, body.name, url=body.url, uri=body.uri, database=body.database)

    try:
        result = await run_in_threadpool(_add)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"message": f"Source « {result['source']['name']} » connectée (lecture seule) et analysée.",
            "source": result["source"], **_summary_payload()}


@app.post("/sources/upload")
async def upload_source(kind: str = Form(...), name: str = Form(""), file: UploadFile = File(...)) -> dict[str, Any]:
    """Importe un fichier : base SQLite (.db, .sqlite, .sqlite3) ou export JSON MongoDB
    ({"collection": [documents]})."""
    if kind == "sqlite":
        suffix = os.path.splitext(file.filename or "")[1].lower()
        if suffix not in {".db", ".sqlite", ".sqlite3"}:
            raise HTTPException(status_code=400, detail="Format SQLite non supporté (.db, .sqlite ou .sqlite3).")
        content = await _read_limited(file, MAX_SQLITE_BYTES)

        def _install() -> dict[str, Any]:
            SOURCES_DIR.mkdir(parents=True, exist_ok=True)
            staging = SOURCES_DIR / f"upload-{uuid.uuid4().hex}.tmp"
            staging.write_bytes(content)
            try:
                with _ingest_lock:
                    return add_uploaded_sqlite(name or os.path.splitext(file.filename or "base")[0], staging)
            finally:
                staging.unlink(missing_ok=True)
    elif kind == "mongodb":
        content = await _read_limited(file, MAX_JSON_BYTES)
        try:
            payload = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise HTTPException(status_code=400, detail="JSON MongoDB invalide (UTF-8 attendu).") from exc

        def _install() -> dict[str, Any]:
            with _ingest_lock:
                return add_uploaded_mongo(name or os.path.splitext(file.filename or "export")[0], payload)
    else:
        raise HTTPException(status_code=400, detail="Import de fichier : type « sqlite » ou « mongodb » attendu.")

    try:
        result = await run_in_threadpool(_install)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"message": f"Source « {result['source']['name']} » importée et analysée.",
            "source": result["source"], **_summary_payload()}


@app.delete("/sources/{source_id}")
def remove_source(source_id: str) -> dict[str, Any]:
    """Retire la source de DataTalk (la base elle-même n'est jamais modifiée)."""
    with _ingest_lock:
        delete_source(source_id)
    return {"message": "Source retirée.", **_summary_payload()}


class SourceUpdate(BaseModel):
    enabled: bool


@app.patch("/sources/{source_id}")
def update_source_state(source_id: str, body: SourceUpdate) -> dict[str, Any]:
    """Active ou désactive une source : désactivée, elle est ignorée pour répondre aux questions."""
    with _ingest_lock:
        source = set_enabled(source_id, body.enabled)
    reset_rag()
    state = "activée" if source.enabled else "désactivée"
    return {"message": f"Source « {source.name} » {state}.", **_summary_payload()}


@app.post("/sources/{source_id}/analyze")
def analyze_one(source_id: str) -> dict[str, Any]:
    get_source(source_id)
    with _ingest_lock:
        result = analyze_workspace([source_id])
    return {"errors": result.get("errors", {}), **_summary_payload()}


@app.post("/analyze")
def analyze() -> dict[str, Any]:
    """Réanalyse toutes les sources, les correspondances et l'index RAG."""
    with _ingest_lock:
        result = analyze_workspace()
    return {"errors": result.get("errors", {}), **_summary_payload()}


@app.get("/docs/schemas")
def schemas() -> dict[str, Any]:
    """Documentation générée de chaque source (/docs est réservé à Swagger)."""
    return {"sources": {s.id: {"name": s.name, "kind": s.kind, **s.docs()} for s in list_sources()}}


@app.get("/mappings")
def get_mappings() -> dict[str, Any]:
    return {"mappings": _with_usage(load_all_mappings())}


@app.put("/mappings")
def put_mappings(body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Remplace les correspondances (confirmer, rejeter une suggestion, en ajouter une à la main)."""
    try:
        with _ingest_lock:
            mappings = save_user_mappings(body.get("mappings"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"mappings": _with_usage(mappings), "workspace": _workspace()}


# ---------------------------------------------------------------------------
# Questions
# ---------------------------------------------------------------------------

def _step_trace(spec: dict[str, Any], result: dict[str, Any] | None) -> dict[str, Any]:
    result = result or {}
    return {
        "source": spec["source"],
        "source_name": result.get("source_name"),
        "kind": result.get("kind"),
        "question": spec["question"],
        "receives": spec.get("in"),
        "sends": spec.get("out"),
        "mapping": spec.get("mapping"),
        "query": result.get("query"),
        "error": result.get("error") or result.get("key_error"),
        "attempts": result.get("attempts"),
        "rows": len(result.get("results") or []),
        "key_count": result.get("key_count"),
        "key_translation": result.get("key_translation"),
        "translated_question": result.get("translated_question"),
        "executed": bool(result),
    }


@app.post("/query", response_model=QueryResponse)
@app.post("/ask", response_model=QueryResponse)
def query(request: QueryRequest) -> QueryResponse:
    question = request.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="La question est vide.")
    llm = active_model()                 # relevé AVANT la question (le choix peut changer pendant)
    reset_usage()
    started = time.perf_counter()
    try:
        state = run(question)
    except ValueError as exc:  # question vide / trop longue
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    # LLMError, DataSourceUnavailable et erreurs inattendues : gestionnaires globaux.

    done = state.get("steps") or []
    specs = (state.get("plan") or {}).get("steps") or []
    results = state.get("merged_results") or []
    execution = {
        "route": state.get("route"),
        "plan_error": state.get("join_error"),
        "plan_detail": state.get("join_detail"),
        "steps": [_step_trace(spec, done[i] if i < len(done) else None) for i, spec in enumerate(specs)],
        "join_stats": state.get("join_stats"),
        "combine": state.get("combine_trace"),
        "llm": llm,
        "llm_usage": get_usage(),
        "duration_seconds": round(time.perf_counter() - started, 1),
    }
    return QueryResponse(
        question=question,
        sources=(state.get("route") or {}).get("sources") or [],
        status=state.get("status", "ok"),
        error=state.get("error"),
        answer=state.get("answer"),
        data=_json_safe(results[:MAX_RESULT_ROWS]),
        execution=_json_safe(execution),
    )


@app.get("/business-rules")
def get_business_rules() -> dict[str, Any]:
    """Règles métier actuellement utilisées par le RAG."""
    rules = load_json(BUSINESS_RULES_FILE, {"rules": []}).get("rules", [])
    return {"rules": [r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in rules]}


@app.post("/upload/business-rules")
async def upload_business_rules(file: UploadFile = File(...)) -> dict[str, Any]:
    content = await _read_limited(file, MAX_RULES_BYTES)
    try:
        save_business_rules(content, file.filename or "business_rules.txt")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    reset_rag()
    return {"message": "Règles métier importées.", "workspace": _workspace()}


@app.post("/claude/test")
def claude_test() -> dict[str, Any]:
    """Teste le modèle principal ACTIF (Claude ou Ollama, selon le choix courant)."""
    return {"ok": True, "response": claude_generate("Réponds uniquement par OK.", max_tokens=20), **active_model()}


class LLMSettingsRequest(BaseModel):
    provider: str = Field(..., description="claude, ollama (local) ou ollama_cloud")
    ollama_model: str | None = None
    ollama_cloud_model: str | None = Field(None, max_length=100)
    mistral_model: str | None = Field(None, max_length=100)
    groq_model: str | None = Field(None, max_length=100)


def _llm_settings() -> dict[str, Any]:
    try:
        models, ollama_error = ollama_installed_models(), None
    except LLMError as exc:
        models, ollama_error = [], str(exc)
    return {
        **active_model(),
        "claude": {"configured": bool(os.getenv("CLAUDE_API_KEY")), "model": claude_model()},
        "ollama": {"url": ollama_base_url(), "model": ollama_model(), "models": models,
                   "available": ollama_error is None, "error": ollama_error},
        # la clé OLLAMA_API_KEY n'est jamais renvoyée : seulement « configurée ou non »
        "ollama_cloud": {"configured": ollama_cloud_configured(), "model": ollama_cloud_model()},
        # services au format OpenAI (Mistral, Groq) : clé jamais renvoyée, liste des modèles lue chez le service
        **{name: {"label": spec["label"], "configured": compat_configured(name), "model": compat_model(name),
                  "models": compat_models(name)} for name, spec in COMPAT_PROVIDERS.items()},
    }


@app.get("/llm/settings")
def get_llm_settings() -> dict[str, Any]:
    """Modèle principal actif et options disponibles (clé Claude, modèles Ollama installés, Ollama Cloud)."""
    return _llm_settings()


@app.put("/llm/settings")
def put_llm_settings(body: LLMSettingsRequest) -> dict[str, Any]:
    """Choisit le modèle principal : Claude, un modèle Ollama installé ou Ollama Cloud (effet immédiat)."""
    if body.provider == "ollama" and body.ollama_model:
        installed = ollama_installed_models()          # LLMError -> 503 si Ollama est arrêté
        if body.ollama_model not in installed:
            raise HTTPException(status_code=422, detail=(
                f"Modèle « {body.ollama_model} » absent d'Ollama. Installés : {', '.join(installed) or 'aucun'}. "
                f"Lancez « ollama pull {body.ollama_model} »."))
    try:
        save_llm_settings(body.provider, body.ollama_model, body.ollama_cloud_model,
                          {"mistral": body.mistral_model, "groq": body.groq_model})
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {**_llm_settings(), "workspace": _workspace()}


@app.post("/llm/test")
def llm_test() -> dict[str, Any]:
    """Vérifie que le serveur de modèles ouverts (Colab, Ollama...) répond."""
    if not open_models_enabled():
        return {"ok": False, "message": "Modèles ouverts non activés : LLM_BASE_URL n'est pas définie "
                                         "(ou DATATALK_GENERATOR=claude) ; les requêtes sont générées par Claude.", **llm_status()}
    return {"ok": True, "response": open_chat("Reply with OK only.", role="general", max_tokens=20), **llm_status()}