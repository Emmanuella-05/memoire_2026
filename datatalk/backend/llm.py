"""Adaptateur Claude API, partagé par tous les agents (classifier, sql_agent,
mongo_agent, join_planner, result_merger).

Point d'entrée unique vers le LLM : aucun agent n'appelle `anthropic`
directement, tous passent par `claude_generate` ou `claude_json`.

Gestion d'erreurs : toute défaillance d'infrastructure (clé absente, API
injoignable, quota, timeout) est convertie en `LLMError`. Les agents la
laissent remonter (HTTP 503) au lieu de la traiter comme une requête
« mal écrite » à corriger.

Deux familles de modèles :
  - le modèle PRINCIPAL (`claude_generate`, `claude_json`) : classifieur, planificateur hybride,
    validateurs et réponse finale (et génération des requêtes sans modèles ouverts).
    Fournisseur au choix : Claude (API Anthropic, défaut) ou Ollama (modèle local open source).
    Le choix se fait dans l'interface (PUT /llm/settings) ou par DATATALK_LLM_PROVIDER.
    Les noms `claude_generate` / `claude_json` sont historiques : ils appellent le fournisseur actif ;
  - modèles OUVERTS (`open_chat`, `open_complete`, en bas de ce fichier) : GÉNÉRATION des
    requêtes SQL et MongoDB. Actifs seulement si LLM_BASE_URL est définie (voir
    `open_models_enabled`) ; sinon les agents génèrent avec Claude, comme avant.
"""

from __future__ import annotations

import json
import os
import time
import re
import threading
from pathlib import Path
from typing import Any

try:
    import anthropic
    from anthropic import Anthropic
except ImportError:  # pragma: no cover
    anthropic = None
    Anthropic = None

DEFAULT_MODEL = "claude-sonnet-5-5"
REQUEST_TIMEOUT_S = float(os.getenv("CLAUDE_TIMEOUT_S", "60"))
MAX_RETRIES = int(os.getenv("CLAUDE_MAX_RETRIES", "2"))


class LLMError(RuntimeError):
    """Le LLM est indisponible ou mal configuré (≠ réponse invalide du LLM)."""


# ---------------------------------------------------------------------------
# Compteur d'usage (appels, tokens) : mesure du coût d'une question pour l'évaluation.
# Compteur global remis à zéro par /query : exact quand les questions sont posées une par une
# (cas de l'évaluation) ; approximatif si plusieurs questions s'exécutent en même temps.
# ---------------------------------------------------------------------------

_usage_lock = threading.Lock()
_usage: dict[str, int] = {"calls": 0, "input_tokens": 0, "output_tokens": 0}


def reset_usage() -> None:
    with _usage_lock:
        _usage.update(calls=0, input_tokens=0, output_tokens=0)


def get_usage() -> dict[str, int]:
    with _usage_lock:
        return dict(_usage)


def _count(input_tokens: Any, output_tokens: Any) -> None:
    with _usage_lock:
        _usage["calls"] += 1
        _usage["input_tokens"] += int(input_tokens or 0)
        _usage["output_tokens"] += int(output_tokens or 0)


def claude_client() -> Any:
    """Create the Anthropic client from CLAUDE_API_KEY."""
    if Anthropic is None:
        raise LLMError("Le paquet 'anthropic' n'est pas installé.")
    api_key = os.getenv("CLAUDE_API_KEY")
    if not api_key:
        raise LLMError("CLAUDE_API_KEY n'est pas configurée.")
    return Anthropic(api_key=api_key, timeout=REQUEST_TIMEOUT_S, max_retries=MAX_RETRIES)


# ---------------------------------------------------------------------------
# Choix du fournisseur du modèle principal : Claude, Ollama local ou Ollama Cloud
# ---------------------------------------------------------------------------
# - "ollama"       : serveur Ollama local (OLLAMA_BASE_URL, sans clé) ; le modèle tourne sur le PC ;
# - "ollama_cloud" : API d'Ollama Cloud (https://ollama.com/api/chat, même format), clé OLLAMA_API_KEY envoyée
#                    dans l'en-tête « Authorization: Bearer » ; le modèle tourne sur les serveurs d'Ollama.

PROVIDERS = ("claude", "ollama", "ollama_cloud", "mistral", "groq")

# Services en ligne au format de l'API OpenAI (POST {base}/chat/completions, clé en « Authorization: Bearer »),
# qui servent des modèles open source. Le modèle peut être choisi dans l'interface (liste lue sur {base}/models).
COMPAT_PROVIDERS: dict[str, dict[str, str]] = {
    "mistral": {"label": "Mistral", "base": "https://api.mistral.ai/v1", "key": "MISTRAL_API_KEY",
                "model_env": "MISTRAL_MODEL", "default": "ministral-8b-latest"},
    "groq": {"label": "Groq", "base": "https://api.groq.com/openai/v1", "key": "GROQ_API_KEY",
             "model_env": "GROQ_MODEL", "default": "openai/gpt-oss-120b"},
}
OLLAMA_DEFAULT_MODEL = "qwen2.5:14b"
OLLAMA_CLOUD_URL = "https://ollama.com"
OLLAMA_CLOUD_DEFAULT_MODEL = "glm-5.3-flash"
OLLAMA_TIMEOUT_S = float(os.getenv("OLLAMA_TIMEOUT_S", "300"))
# Ollama limite le contexte à quelques milliers de tokens par défaut et TRONQUE le prompt en silence :
# le schéma des deux bases + les règles métier dépassent vite cette taille.
# 8192 : suffit pour le schéma des 4 bases de la démo et réduit la mémoire du modèle (cache KV) de moitié.
OLLAMA_NUM_CTX = int(os.getenv("OLLAMA_NUM_CTX", "8192"))
# Durée pendant laquelle Ollama garde le modèle en mémoire après une question (libère la RAM ensuite).
OLLAMA_KEEP_ALIVE = os.getenv("OLLAMA_KEEP_ALIVE", "5m")
OLLAMA_MAX_CTX = int(os.getenv("OLLAMA_MAX_CTX", "32768"))


def _ollama_ctx(system: str, prompt: str, max_tokens: int) -> int:
    """Contexte juste suffisant : OLLAMA_NUM_CTX, agrandi par paliers (×2) si le prompt ne tient pas.

    Estimation prudente : ~3 caractères par token (français, SQL, JSON). Évite la troncature silencieuse
    d'Ollama sans réserver en permanence la mémoire d'un grand contexte.
    """
    needed = (len(system or "") + len(prompt)) // 3 + max_tokens + 256
    ctx = OLLAMA_NUM_CTX
    while ctx < needed and ctx < OLLAMA_MAX_CTX:
        ctx *= 2
    return min(ctx, OLLAMA_MAX_CTX)

_settings_lock = threading.Lock()
_settings_cache: dict[str, Any] | None = None


def _settings_file() -> Path:
    data_dir = os.getenv("DATATALK_DATA_DIR") or Path(__file__).resolve().parents[1] / "data"
    return Path(data_dir) / "llm_settings.json"


def _saved_settings() -> dict[str, Any]:
    """Choix fait dans l'interface (persisté dans data/llm_settings.json), prioritaire sur le .env."""
    global _settings_cache
    with _settings_lock:
        if _settings_cache is None:
            try:
                loaded = json.loads(_settings_file().read_text(encoding="utf-8"))
                _settings_cache = loaded if isinstance(loaded, dict) else {}
            except (OSError, ValueError):
                _settings_cache = {}
        return dict(_settings_cache)


def current_provider() -> str:
    provider = (_saved_settings().get("provider") or os.getenv("DATATALK_LLM_PROVIDER") or "claude").strip().lower()
    return provider if provider in PROVIDERS else "claude"


def claude_model() -> str:
    return os.getenv("CLAUDE_MODEL") or DEFAULT_MODEL


def ollama_model() -> str:
    return _saved_settings().get("ollama_model") or os.getenv("OLLAMA_MODEL") or OLLAMA_DEFAULT_MODEL


def ollama_base_url() -> str:
    return (os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434").strip().rstrip("/")


def ollama_cloud_model() -> str:
    return _saved_settings().get("ollama_cloud_model") or os.getenv("OLLAMA_CLOUD_MODEL") or OLLAMA_CLOUD_DEFAULT_MODEL


def ollama_cloud_configured() -> bool:
    return bool((os.getenv("OLLAMA_API_KEY") or "").strip())


def compat_model(provider: str) -> str:
    spec = COMPAT_PROVIDERS[provider]
    return _saved_settings().get(f"{provider}_model") or os.getenv(spec["model_env"]) or spec["default"]


def compat_configured(provider: str) -> bool:
    return bool((os.getenv(COMPAT_PROVIDERS[provider]["key"]) or "").strip())


_compat_models_cache: dict[str, tuple[float, list[str]]] = {}


def compat_models(provider: str) -> list[str]:
    """Modèles proposés par le service (GET {base}/models), mis en cache 10 minutes. [] si indisponible."""
    import time

    import httpx

    if not compat_configured(provider):
        return []
    cached = _compat_models_cache.get(provider)
    if cached and time.time() - cached[0] < 600:
        return cached[1]
    spec = COMPAT_PROVIDERS[provider]
    try:
        response = httpx.get(f"{spec['base']}/models", timeout=10,
                             headers={"Authorization": f"Bearer {os.getenv(spec['key'], '').strip()}"})
        response.raise_for_status()
        models = sorted({m.get("id", "") for m in response.json().get("data", []) if m.get("id")})
    except (httpx.HTTPError, ValueError):
        return []
    _compat_models_cache[provider] = (time.time(), models)
    return models


def active_model() -> dict[str, str]:
    """Fournisseur et modèle utilisés par le modèle principal (affichés dans la traçabilité)."""
    provider = current_provider()
    if provider in COMPAT_PROVIDERS:
        return {"provider": provider, "model": compat_model(provider)}
    model = {"ollama": ollama_model, "ollama_cloud": ollama_cloud_model}.get(provider, claude_model)()
    return {"provider": provider, "model": model}


def save_llm_settings(provider: str, ollama_model_name: str | None = None,
                      ollama_cloud_model_name: str | None = None,
                      compat_model_names: dict[str, str | None] | None = None) -> dict[str, Any]:
    """Enregistre le choix fait dans l'interface (pris en compte dès la question suivante)."""
    global _settings_cache
    provider = (provider or "").strip().lower()
    if provider not in PROVIDERS:
        raise ValueError(f"Fournisseur inconnu : {provider!r} (attendu : {', '.join(PROVIDERS)}).")
    settings = _saved_settings()
    settings["provider"] = provider
    if ollama_model_name:
        settings["ollama_model"] = ollama_model_name.strip()
    if ollama_cloud_model_name:
        settings["ollama_cloud_model"] = ollama_cloud_model_name.strip()
    for name, model in (compat_model_names or {}).items():
        if model and name in COMPAT_PROVIDERS:
            settings[f"{name}_model"] = model.strip()
    path = _settings_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _settings_lock:
        path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
        _settings_cache = settings
    return settings


def ollama_installed_models() -> list[str]:
    """Modèles téléchargés dans Ollama (`ollama pull ...`). LLMError si Ollama est injoignable."""
    import httpx

    try:
        response = httpx.get(f"{ollama_base_url()}/api/tags", timeout=5)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise LLMError(f"Ollama injoignable ({ollama_base_url()}) : lancez « ollama serve ». Détail : {exc}") from exc
    return sorted(m.get("name", "") for m in response.json().get("models", []) if m.get("name"))


def _ollama_generate(prompt: str, *, system: str | None, max_tokens: int, json_mode: bool,
                     cloud: bool = False) -> str:
    """POST /api/chat vers Ollama local, ou vers Ollama Cloud (`cloud=True`, clé OLLAMA_API_KEY)."""
    import httpx

    model = ollama_cloud_model() if cloud else ollama_model()
    base_url = OLLAMA_CLOUD_URL if cloud else ollama_base_url()
    headers: dict[str, str] = {}
    if cloud:
        key = (os.getenv("OLLAMA_API_KEY") or "").strip()
        if not key:
            raise LLMError("OLLAMA_API_KEY n'est pas configurée (clé à créer sur ollama.com, à mettre dans datatalk/.env).")
        headers["Authorization"] = f"Bearer {key}"
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system or "You are a precise assistant for the DataTalk NL-to-Query system."},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "options": {"temperature": 0, "num_predict": max_tokens},
    }
    if not cloud:
        payload["keep_alive"] = OLLAMA_KEEP_ALIVE          # garde le modèle en mémoire entre deux questions
        payload["options"]["num_ctx"] = _ollama_ctx(system, prompt, max_tokens)   # côté cloud : réglé par Ollama
    if json_mode:
        payload["format"] = "json"     # Ollama contraint la sortie à un JSON valide
    label = "Ollama Cloud" if cloud else "Ollama"
    try:
        response = httpx.post(f"{base_url}/api/chat", json=payload, headers=headers, timeout=OLLAMA_TIMEOUT_S)
    except httpx.HTTPError as exc:
        hint = "vérifiez la connexion Internet" if cloud else "lancez « ollama serve »"
        raise LLMError(f"{label} injoignable ({base_url}) : {hint}. Détail : {type(exc).__name__}") from exc
    if cloud and response.status_code in (401, 402, 429):
        reason = {401: "clé OLLAMA_API_KEY refusée (absente ou incorrecte)",
                  402: "crédits d'utilisation épuisés sur ollama.com",
                  429: "limite d'utilisation atteinte sur ollama.com"}[response.status_code]
        raise LLMError(f"Ollama Cloud a répondu HTTP {response.status_code} : {reason}.")
    if response.status_code == 404:
        raise LLMError(f"Modèle {label} « {model} » introuvable" +
                       (" (liste : https://ollama.com/api/tags)." if cloud else f" : lancez « ollama pull {model} »."))
    if response.status_code >= 400:
        raise LLMError(f"{label} a répondu HTTP {response.status_code} : {response.text[:300]}")
    try:
        data = response.json()
        _count(data.get("prompt_eval_count"), data.get("eval_count"))
        return data["message"]["content"] or ""
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMError(f"Réponse inattendue de {label} : {response.text[:200]!r}") from exc


COMPAT_MAX_WAIT_S = float(os.getenv("COMPAT_MAX_WAIT_S", "90"))           # une attente au plus
COMPAT_MAX_TOTAL_WAIT_S = float(os.getenv("COMPAT_MAX_TOTAL_WAIT_S", "600"))   # par appel au LLM


def _retry_after(response: Any) -> float | None:
    """Délai d'attente demandé par le serveur (en-tête retry-after, ou « try again in 1m2.5s »)."""
    import re as _re
    header = response.headers.get("retry-after")
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    m = _re.search(r"try again in (?:(\d+)h)?(?:(\d+)m)?([\d.]+)?(ms|s)?", response.text)
    if not m:
        return None
    h, mi, sec, unit = m.groups()
    seconds = float(sec or 0) / (1000 if unit == "ms" else 1)
    return int(h or 0) * 3600 + int(mi or 0) * 60 + seconds


def _compat_generate(provider: str, prompt: str, *, system: str | None, max_tokens: int, json_mode: bool) -> str:
    """POST {base}/chat/completions (format OpenAI) vers Mistral ou Groq."""
    import httpx

    spec = COMPAT_PROVIDERS[provider]
    label, model = spec["label"], compat_model(provider)
    key = (os.getenv(spec["key"]) or "").strip()
    if not key:
        raise LLMError(f"{spec['key']} n'est pas configurée (clé {label} à mettre dans datatalk/.env).")
    # Les modèles « à raisonnement » (gpt-oss…) comptent leur réflexion dans max_tokens : on laisse de la marge.
    budget = max_tokens + (2000 if "gpt-oss" in model else 0)
    payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system or "You are a precise assistant for the DataTalk NL-to-Query system."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0,
        "max_tokens": budget,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {key}"}
    try:
        # Limite par minute de l'offre gratuite (HTTP 429) : on attend le délai indiqué par le serveur et on
        # réessaie. Une attente plus longue que COMPAT_MAX_WAIT_S (quota du jour épuisé) remonte en erreur.
        waited = 0.0
        while True:
            response = httpx.post(f"{spec['base']}/chat/completions", json=payload, headers=headers,
                                  timeout=OLLAMA_TIMEOUT_S)
            if response.status_code == 400 and json_mode and "response_format" in response.text:
                payload.pop("response_format")       # modèle sans mode JSON : le JSON est extrait de la réponse
                continue
            if response.status_code != 429:
                break
            delay = _retry_after(response)
            if delay is None or delay > COMPAT_MAX_WAIT_S or waited + delay > COMPAT_MAX_TOTAL_WAIT_S:
                break
            time.sleep(delay + 0.5)
            waited += delay + 0.5
    except httpx.HTTPError as exc:
        raise LLMError(f"{label} injoignable ({spec['base']}) : vérifiez la connexion Internet. "
                       f"Détail : {type(exc).__name__}") from exc
    if response.status_code in (401, 402, 403, 429):
        reason = {401: f"clé {spec['key']} refusée (absente ou incorrecte)", 402: "crédits épuisés",
                  403: "accès refusé à ce modèle pour cette clé",
                  429: "limite d'utilisation atteinte (offre gratuite : attendez ou changez de modèle)"}[response.status_code]
        raise LLMError(f"{label} a répondu HTTP {response.status_code} : {reason}.")
    if response.status_code == 404:
        raise LLMError(f"Modèle {label} « {model} » introuvable : choisissez-en un autre dans le sélecteur de modèle.")
    if response.status_code >= 400:
        raise LLMError(f"{label} a répondu HTTP {response.status_code} : {response.text[:300]}")
    try:
        data = response.json()
        usage = data.get("usage") or {}
        _count(usage.get("prompt_tokens"), usage.get("completion_tokens"))
        return data["choices"][0]["message"].get("content") or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"Réponse inattendue de {label} : {response.text[:200]!r}") from exc


def claude_generate(prompt: str, *, system: str | None = None,
                    max_tokens: int = 1200, json_mode: bool = False) -> str:
    """Appel unique au modèle principal, utilisé par tous les agents du graphe.

    Fournisseur actif (voir `current_provider`) : Claude (modèle CLAUDE_MODEL), Ollama local
    (modèle choisi dans l'interface ou OLLAMA_MODEL) ou Ollama Cloud (OLLAMA_CLOUD_MODEL, clé
    OLLAMA_API_KEY). `json_mode` demande à Ollama une sortie JSON stricte ; Claude n'en a pas besoin.
    """
    provider = current_provider()
    if provider in COMPAT_PROVIDERS:
        return _compat_generate(provider, prompt, system=system, max_tokens=max_tokens, json_mode=json_mode)
    if provider in ("ollama", "ollama_cloud"):
        return _ollama_generate(prompt, system=system, max_tokens=max_tokens, json_mode=json_mode,
                                cloud=provider == "ollama_cloud")
    client = claude_client()
    model = claude_model()
    try:
        message = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=system or "You are a precise assistant for the DataTalk NL-to-Query system.",
            messages=[{"role": "user", "content": prompt}],
        )
    except Exception as exc:
        # Erreurs de l'API Anthropic (auth, quota, réseau, modèle inconnu...)
        if anthropic is not None and isinstance(exc, anthropic.APIError):
            raise LLMError(f"Appel à l'API Claude impossible ({type(exc).__name__}) : {exc}") from exc
        raise LLMError(f"Appel à l'API Claude impossible : {exc}") from exc
    usage = getattr(message, "usage", None)
    _count(getattr(usage, "input_tokens", 0), getattr(usage, "output_tokens", 0))
    return "".join(
        block.text for block in message.content
        if getattr(block, "type", None) == "text"
    )


def extract_json(raw: str) -> dict[str, Any]:
    """Parse une réponse LLM censée être un objet JSON (tolère le texte
    ou les blocs markdown autour). Lève ValueError si rien d'exploitable."""
    text = raw.strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError(f"Réponse du modèle sans JSON exploitable : {raw[:200]!r}")
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON invalide dans la réponse du modèle : {exc}") from exc
    if not isinstance(parsed, dict):
        raise ValueError("La réponse du modèle doit être un objet JSON.")
    return parsed


def claude_json(prompt: str, *, system: str | None = None, max_tokens: int = 500,
                parse_retries: int = 1) -> dict[str, Any]:
    """Appelle Claude et parse un objet JSON. Si la réponse est illisible, on
    redemande une fois en rappelant le format. Lève ValueError si l'échec
    persiste, LLMError si l'API est indisponible."""
    current = prompt
    last_error: ValueError | None = None
    # Le modèle peut raisonner quelques lignes avant d'écrire le JSON : un budget trop serré coupe la
    # réponse avant l'objet JSON (réponse « vide »). Budget minimal, doublé à chaque relance.
    budget = max(max_tokens, 1024)
    for _ in range(parse_retries + 1):
        raw = claude_generate(current, system=system, max_tokens=budget, json_mode=True)
        budget *= 2
        try:
            return extract_json(raw)
        except ValueError as exc:
            last_error = exc
            current = (
                f"{prompt}\n\nTa réponse précédente était inutilisable ({exc}). "
                "Réponds UNIQUEMENT avec l'objet JSON demandé, sans autre texte."
            )
    assert last_error is not None
    raise last_error

# ---------------------------------------------------------------------------
# Modèles ouverts (génération des requêtes SQL / MongoDB)
# ---------------------------------------------------------------------------
# Serveur compatible OpenAI : colab/llm_server.py (Google Colab, GPU) ou Ollama / vLLM / llama.cpp.
# Un modèle par rôle, choisi dans le .env :
#   "sql"     : génération SQL        (SQLCoder, prompt brut -> /v1/completions)
#   "mongo"   : génération MongoDB   (Qwen2.5-Coder, chat -> /v1/chat/completions)
#   "general" : corrections et traduction de la question (Qwen2.5-Coder, chat)

OPEN_ROLES = ("sql", "mongo", "general")
OPEN_DEFAULT_MODELS = {"sql": "sqlcoder-7b-2", "mongo": "qwen2.5-coder-7b", "general": "qwen2.5-coder-7b"}
OPEN_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "180"))      # un GPU Colab est lent au premier appel
OPEN_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "2"))
_OPEN_RETRY_STATUS = {502, 503, 504}


def open_models_enabled() -> bool:
    """Génération par modèles ouverts : LLM_BASE_URL définie, sauf si DATATALK_GENERATOR=claude
    (permet de comparer Claude et les modèles ouverts sans toucher à l'URL)."""
    if os.getenv("DATATALK_GENERATOR", "open").strip().lower() == "claude":
        return False
    return bool((os.getenv("LLM_BASE_URL") or "").strip())


def fix_with_open_models() -> bool:
    """Les corrections (tentatives 2 et 3) sont faites par le modèle ouvert (défaut) ou par Claude
    (DATATALK_FIX_WITH=claude : plus fiable pour corriger, mais l'appel Claude est payant)."""
    return open_models_enabled() and os.getenv("DATATALK_FIX_WITH", "open").strip().lower() != "claude"


def open_model_for(role: str) -> str:
    if role not in OPEN_ROLES:
        raise ValueError(f"Rôle LLM inconnu : {role!r}")
    return os.getenv(f"LLM_MODEL_{role.upper()}") or OPEN_DEFAULT_MODELS[role]


def llm_status() -> dict[str, Any]:
    """Configuration visible (sans secret), pour /workspace."""
    enabled = open_models_enabled()
    return {
        "llm_provider": active_model()["provider"],
        "llm_model": active_model()["model"],
        "generation": "open" if enabled else "claude",
        "llm_models": {role: open_model_for(role) for role in OPEN_ROLES} if enabled else None,
    }


def _open_base_url() -> str:
    url = (os.getenv("LLM_BASE_URL") or "").strip().rstrip("/")
    if not url:
        raise LLMError("LLM_BASE_URL n'est pas configurée (URL du serveur de modèles ouverts).")
    return url[:-3] if url.endswith("/v1") else url


def _open_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    data = _open_post_raw(path, payload)
    usage = data.get("usage") if isinstance(data, dict) else None
    _count((usage or {}).get("prompt_tokens"), (usage or {}).get("completion_tokens"))
    return data


def _open_post_raw(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    import time

    import httpx

    url = f"{_open_base_url()}{path}"
    headers = {"Content-Type": "application/json", "ngrok-skip-browser-warning": "1"}
    key = os.getenv("LLM_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    last: Exception | None = None
    for attempt in range(OPEN_MAX_RETRIES + 1):
        try:
            response = httpx.post(url, json=payload, headers=headers, timeout=OPEN_TIMEOUT_S)
        except httpx.HTTPError as exc:   # réseau, timeout, DNS...
            last = exc
        else:
            if response.status_code in _OPEN_RETRY_STATUS:
                last = LLMError(f"HTTP {response.status_code}")
            elif response.status_code in (401, 403):
                raise LLMError("Le serveur de modèles ouverts refuse la clé (vérifiez LLM_API_KEY).")
            elif response.status_code >= 400:
                try:
                    detail = str(response.json().get("detail") or response.text[:300])
                except (ValueError, AttributeError):
                    detail = response.text[:300]
                hint = (" Regardez la sortie de la cellule Colab qui exécute llm_server.py (trace complète ; "
                        "mémoire GPU saturée ?).") if response.status_code >= 500 else ""
                raise LLMError(f"Le serveur de modèles ouverts a répondu HTTP {response.status_code} : {detail}.{hint}")
            else:
                try:
                    return response.json()
                except ValueError as exc:
                    raise LLMError(f"Réponse illisible du serveur de modèles ouverts : {response.text[:200]!r}") from exc
        if attempt < OPEN_MAX_RETRIES:
            time.sleep(1.5 * (attempt + 1))
    raise LLMError(f"Serveur de modèles ouverts injoignable ({url}) : {last}")


def open_chat(prompt: str, *, system: str | None = None, role: str = "general",
              max_tokens: int = 1200, temperature: float = 0.0) -> str:
    """Appel chat d'un modèle ouvert instruct. Retourne le texte généré."""
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    data = _open_post("/v1/chat/completions", {
        "model": open_model_for(role), "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
    })
    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"Réponse inattendue du serveur de modèles ouverts : {str(data)[:200]}") from exc


def open_complete(prompt: str, *, role: str = "sql", max_tokens: int = 400,
                  stop: list[str] | None = None, num_beams: int = 1) -> str:
    """Appel « completion » brut (modèles non-chat comme SQLCoder), décodage déterministe ;
    `num_beams` > 1 active la recherche par faisceaux."""
    payload: dict[str, Any] = {"model": open_model_for(role), "prompt": prompt, "max_tokens": max_tokens,
                               "temperature": 0.0, "num_beams": num_beams}
    if stop:
        payload["stop"] = stop
    data = _open_post("/v1/completions", payload)
    try:
        return data["choices"][0]["text"] or ""
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError(f"Réponse inattendue du serveur de modèles ouverts : {str(data)[:200]}") from exc
