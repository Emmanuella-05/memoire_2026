import React, { useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { marked } from "marked";
import DOMPurify from "dompurify";
import "./style.css";

const API_URL = import.meta.env.VITE_API_URL || "http://localhost:8000";
const KIND_LABELS = { sqlite: "SQLite", postgres: "PostgreSQL", mysql: "MySQL", mongodb: "MongoDB" };
const PROVIDER_LABELS = { claude: "Claude", ollama: "Ollama local", ollama_cloud: "Ollama Cloud", mistral: "Mistral", groq: "Groq" };
const COMPAT = ["mistral", "groq"];   // services en ligne de modèles open source (format OpenAI)
const STORE_KEY = "datatalk.conversations.v1";
const SUGGESTIONS = [
  { title: "Une base", text: "Quelles sont les 5 villes qui comptent le plus de clients ?" },
  { title: "Deux bases", text: "Pour chaque ville, combien de clients ont signalé un produit endommagé au SAV ?" },
  { title: "Trois bases", text: "Combien de produits par catégorie ont été retournés pour casse par des clients parisiens ?" },
  { title: "Indicateur", text: "Quel transporteur a le plus fort taux de livraisons en retard ?" },
];

// ---------------------------------------------------------------------------
// API et stockage local
// ---------------------------------------------------------------------------

async function api(path, options) {
  let response;
  try {
    response = await fetch(`${API_URL}${path}`, options);
  } catch {
    throw new Error("Backend injoignable. Vérifiez qu'il est lancé et que VITE_API_URL est correct.");
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    // réponse non JSON
  }
  if (!response.ok) {
    let detail = data?.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join(" ; ");
    throw new Error(detail || `Erreur API ${response.status}`);
  }
  return data;
}

const jsonBody = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

// Les conversations restent dans CE navigateur (localStorage) : pratique, mais pas partagé ni sauvegardé.
function loadConversations() {
  try {
    const raw = window.localStorage.getItem(STORE_KEY);
    return raw ? JSON.parse(raw) : [];
  } catch {
    return [];
  }
}

function saveConversations(conversations) {
  // on ne garde que 50 lignes de données par réponse pour rester sous la limite du navigateur
  const slim = conversations.slice(0, 50).map((c) => ({
    ...c,
    messages: c.messages.map((m) => (m.result ? { ...m, result: { ...m.result, data: (m.result.data || []).slice(0, 50) } } : m)),
  }));
  try {
    window.localStorage.setItem(STORE_KEY, JSON.stringify(slim));
  } catch {
    try {
      window.localStorage.setItem(STORE_KEY, JSON.stringify(slim.slice(0, 10)));
    } catch {
      // stockage indisponible (navigation privée...) : l'historique ne sera pas conservé
    }
  }
}

const newId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;

// ---------------------------------------------------------------------------
// Petits composants
// ---------------------------------------------------------------------------

const ICONS = {
  plus: "M12 5v14M5 12h14",
  chat: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z",
  db: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zm0 0v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  book: "M4 4h10a4 4 0 0 1 4 4v12H8a4 4 0 0 1-4-4V4zm4 16a4 4 0 0 1 0-8h10",
  menu: "M4 6h16M4 12h16M4 18h16",
  send: "M5 12h14M13 6l6 6-6 6",
  trash: "M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13",
  x: "M6 6l12 12M18 6 6 18",
  refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
  chevron: "M8 10l4 4 4-4",
  copy: "M8 8h11v11H8zM5 16V5h11",
};

function Icon({ name, size = 18 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

function Markdown({ text }) {
  // Le texte vient d'un LLM : on le nettoie (DOMPurify) avant de l'afficher comme du HTML.
  const html = useMemo(() => DOMPurify.sanitize(marked.parse(text || "", { gfm: true, breaks: true })), [text]);
  return <div className="markdown" dangerouslySetInnerHTML={{ __html: html }} />;
}

function Switch({ checked, onChange, disabled, label }) {
  return (
    <button type="button" role="switch" aria-checked={checked} aria-label={label} disabled={disabled}
      className={`switch ${checked ? "on" : ""}`} onClick={() => onChange(!checked)}>
      <span />
    </button>
  );
}

function Modal({ title, onClose, children }) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <h2>{title}</h2>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Fermer"><Icon name="x" /></button>
        </div>
        {children}
      </div>
    </div>
  );
}

function DataTable({ rows }) {
  if (!rows?.length) return <p className="muted">Aucune ligne.</p>;
  const shown = rows.slice(0, 50);
  const columns = [...new Set(shown.flatMap((row) => Object.keys(row)))];
  const cell = (v) => (v !== null && typeof v === "object" ? JSON.stringify(v) : String(v ?? ""));
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{columns.map((c) => <th key={c}>{c}</th>)}</tr></thead>
        <tbody>
          {shown.map((row, i) => <tr key={i}>{columns.map((c) => <td key={c}>{cell(row[c])}</td>)}</tr>)}
        </tbody>
      </table>
      {rows.length > shown.length && <p className="muted small">{shown.length} lignes affichées sur {rows.length}.</p>}
    </div>
  );
}

function Trace({ execution }) {
  const { route, steps = [], plan_detail, join_stats, combine } = execution || {};
  return (
    <div className="trace">
      {route?.mode === "catalogue" && <p><b>Type :</b> question sur les données disponibles (réponse tirée de la description des sources, sans requête)</p>}
      {route && <p><b>Bases {route.mode === "catalogue" ? "décrites" : "choisies"} :</b> {route.sources.join(", ")}{route.reason ? ` — ${route.reason}` : ""}</p>}
      {plan_detail && <p className="error-text small"><b>Détail du plan refusé :</b> {plan_detail}</p>}
      {steps.length > 0 && (
        <ol className="steps">
          {steps.map((s, i) => (
            <li key={i} className={s.error ? "step has-error" : s.executed ? "step" : "step skipped"}>
              <div className="step-head">
                <span className={`kind kind-${s.kind || ""}`}>{KIND_LABELS[s.kind] || s.source}</span>
                <b>{s.source_name || s.source}</b>
                {steps.length > 1 && <span className="muted"> — {s.question}</span>}
              </div>
              {s.receives && <p className="muted small">Reçoit les identifiants filtrés sur {s.receives.container}.{s.receives.key}</p>}
              {s.key_translation && (
                <p className="muted small">
                  Valeurs rapprochées ({NORMALIZE_LABELS[s.key_translation.mode] || s.key_translation.mode}) : {s.key_translation.matched} identifiant(s)
                  sur {s.key_translation.received} retrouvé(s) dans cette base
                  {s.key_translation.examples?.length ? `, ex. ${s.key_translation.examples.map(([a, b]) => `${a} → ${b ?? "?"}`).join(", ")}` : ""}
                </p>
              )}
              {s.query && <pre className="query">{s.query}</pre>}
              <p className="muted small">
                {s.executed
                  ? `${s.rows} ligne(s) · ${s.attempts} tentative(s)${s.key_count != null ? ` · ${s.key_count} identifiant(s) transmis (${s.sends.container}.${s.sends.key})` : ""}`
                  : "Non exécutée (une étape précédente n'a rien transmis ou a échoué)."}
              </p>
              {s.error && <p className="error-text small">{s.error}</p>}
            </li>
          ))}
        </ol>
      )}
      {join_stats && (
        <p className="muted small">Fusion des deux dernières étapes : {join_stats.joined_rows} lignes.</p>
      )}
      {combine && (
        <div className="step combine">
          <div className="step-head"><span className="kind">Calcul</span> <b>Réunion des résultats et calcul final</b>
            <span className="muted"> — {combine.instruction}</span></div>
          <p className="muted small">
            {combine.per_step_rows?.join(" + ")} ligne(s) réunies en mémoire sur les clés des correspondances : {combine.combined_rows} ligne(s).
            {combine.attempts ? ` ${combine.attempts} tentative(s).` : ""} Calcul exécuté dans une base temporaire en mémoire, sans accès à vos bases.
          </p>
          {combine.sql && <pre className="query">{combine.sql}</pre>}
          {combine.error && <p className="error-text small">{combine.error}</p>}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Discussion
// ---------------------------------------------------------------------------

function AssistantMessage({ message }) {
  const [panel, setPanel] = useState(null);
  const [copied, setCopied] = useState(false);
  const result = message.result;
  if (message.error) {
    return (
      <div className="msg assistant">
        <div className="avatar">DT</div>
        <div className="bubble error-bubble"><p>{message.error}</p></div>
      </div>
    );
  }
  const status = result.status || "ok";
  const ex = result.execution || {};
  const llm = ex.llm;
  const rows = result.data || [];

  async function copy() {
    try {
      await navigator.clipboard.writeText(result.answer || "");
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // presse-papiers indisponible
    }
  }

  return (
    <div className="msg assistant">
      <div className="avatar">DT</div>
      <div className="bubble">
        {status !== "ok" && <span className={`badge ${status}`}>{status === "no_data" ? "Aucune donnée" : "Erreur"}</span>}
        <Markdown text={result.answer} />
        <div className="msg-meta">
          {llm && <span>{PROVIDER_LABELS[llm.provider] || llm.provider} · {llm.model}</span>}
          {ex.duration_seconds != null && <span>{ex.duration_seconds} s</span>}
          {result.sources?.length > 0 && <span>{result.sources.length} base(s)</span>}
        </div>
        <div className="msg-actions">
          {rows.length > 0 && (
            <button type="button" className={panel === "data" ? "chip active" : "chip"}
              onClick={() => setPanel(panel === "data" ? null : "data")}>Données ({rows.length})</button>
          )}
          <button type="button" className={panel === "trace" ? "chip active" : "chip"}
            onClick={() => setPanel(panel === "trace" ? null : "trace")}>Traçabilité</button>
          <button type="button" className="chip" onClick={copy}>{copied ? "Copié ✓" : "Copier"}</button>
        </div>
        {panel === "data" && <DataTable rows={rows} />}
        {panel === "trace" && <Trace execution={ex} />}
      </div>
    </div>
  );
}

function Composer({ onSend, disabled, activeSources, onOpenSources }) {
  const [text, setText] = useState("");
  const ref = useRef(null);

  useEffect(() => {
    const el = ref.current;
    if (el) {
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
    }
  }, [text]);

  function submit() {
    if (!text.trim() || disabled) return;
    onSend(text.trim());
    setText("");
  }

  return (
    <div className="composer-wrap">
      <div className="composer">
        <textarea ref={ref} rows={1} value={text} placeholder="Posez une question sur vos données…"
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              submit();
            }
          }} />
        <div className="composer-bar">
          <button type="button" className="chip" onClick={onOpenSources} title="Gérer les sources">
            <Icon name="db" size={15} /> {activeSources} source(s) active(s)
          </button>
          <button type="button" className="send" onClick={submit} disabled={disabled || !text.trim()} aria-label="Envoyer">
            <Icon name="send" />
          </button>
        </div>
      </div>
      <p className="muted small center">Les bases sont interrogées en lecture seule. Vérifiez les chiffres importants dans la traçabilité.</p>
    </div>
  );
}

function ChatView({ conversation, loading, onSend, activeSources, onOpenSources }) {
  const endRef = useRef(null);
  const messages = conversation?.messages || [];
  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length, loading]);

  return (
    <div className="chat">
      <div className="thread">
        {messages.length === 0 ? (
          <div className="welcome">
            <h1>Que voulez-vous savoir sur vos données ?</h1>
            <p className="muted">DataTalk interroge vos bases SQLite, PostgreSQL, MySQL et MongoDB, une ou plusieurs à la fois.</p>
            <div className="suggestions">
              {SUGGESTIONS.map((s) => (
                <button type="button" key={s.text} className="suggestion" onClick={() => onSend(s.text)} disabled={loading}>
                  <span className="muted small">{s.title}</span>
                  <span>{s.text}</span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((m, i) => (m.role === "user"
            ? <div key={i} className="msg user"><div className="bubble">{m.text}</div></div>
            : <AssistantMessage key={i} message={m} />))
        )}
        {loading && (
          <div className="msg assistant">
            <div className="avatar">DT</div>
            <div className="bubble"><span className="typing"><i /><i /><i /></span> <span className="muted">Analyse des bases…</span></div>
          </div>
        )}
        <div ref={endRef} />
      </div>
      <Composer onSend={onSend} disabled={loading} activeSources={activeSources} onOpenSources={onOpenSources} />
    </div>
  );
}

// ---------------------------------------------------------------------------
// Choix du modèle (en-tête, comme le sélecteur de modèle des assistants)
// ---------------------------------------------------------------------------

function ModelPicker() {
  const [settings, setSettings] = useState(null);
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  async function load() {
    try {
      setSettings(await api("/llm/settings"));
    } catch (err) {
      setMessage(err.message);
    }
  }
  useEffect(() => {
    load();
  }, []);

  async function choose(provider, extra = {}) {
    setBusy(true);
    setMessage("");
    try {
      setSettings(await api("/llm/settings", jsonBody("PUT", { provider, ...extra })));
    } catch (err) {
      setMessage(`Erreur : ${err.message}`);
    } finally {
      setBusy(false);
    }
  }

  async function test() {
    setBusy(true);
    setMessage("Test en cours…");
    try {
      const data = await api("/claude/test", { method: "POST" });
      setMessage(`✓ ${PROVIDER_LABELS[data.provider] || data.provider} (${data.model}) répond.`);
    } catch (err) {
      setMessage(`Erreur : ${err.message}`);
    } finally {
      setBusy(false);
    }
  }

  if (!settings) return <span className="muted small">{message || "…"}</span>;
  const { provider, model, claude, ollama, ollama_cloud: cloud } = settings;
  const options = [
    { id: "claude", title: "Claude", detail: claude.model, note: claude.configured ? "" : "clé absente" },
    { id: "ollama", title: "Ollama local", detail: ollama.model, note: ollama.available ? "sur ce PC" : "indisponible", disabled: !ollama.available },
    ...(cloud ? [{ id: "ollama_cloud", title: "Ollama Cloud", detail: cloud.model, note: cloud.configured ? "en ligne" : "clé absente" }] : []),
    ...COMPAT.filter((id) => settings[id]).map((id) => ({
      id, title: settings[id].label, detail: settings[id].model,
      note: settings[id].configured ? "open source, en ligne" : `clé ${id.toUpperCase()}_API_KEY absente`,
    })),
  ];
  const compat = COMPAT.includes(provider) ? settings[provider] : null;

  return (
    <div className="model-picker">
      <button type="button" className="model-btn" onClick={() => setOpen(!open)} aria-expanded={open}>
        <b>{PROVIDER_LABELS[provider]}</b> <span className="muted">{model}</span> <Icon name="chevron" size={16} />
      </button>
      {open && (
        <div className="menu" onMouseLeave={() => setOpen(false)}>
          {options.map((o) => (
            <button type="button" key={o.id} className={`menu-item ${provider === o.id ? "selected" : ""}`}
              disabled={busy || o.disabled} onClick={() => choose(o.id)}>
              <span><b>{o.title}</b><br /><span className="muted small">{o.detail}{o.note ? ` · ${o.note}` : ""}</span></span>
              {provider === o.id && <span>✓</span>}
            </button>
          ))}
          {compat && compat.models.length > 0 && (
            <label className="menu-select">
              <span className="muted small">Modèle {compat.label}</span>
              <select value={compat.model} onChange={(e) => choose(provider, { [`${provider}_model`]: e.target.value })} disabled={busy}>
                {[...new Set([compat.model, ...compat.models])].map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </label>
          )}
          {ollama.available && ollama.models.length > 1 && (
            <label className="menu-select">
              <span className="muted small">Modèle Ollama local</span>
              <select value={ollama.model} onChange={(e) => choose(provider, { ollama_model: e.target.value })} disabled={busy}>
                {ollama.models.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </label>
          )}
          <div className="menu-foot">
            <button type="button" className="chip" onClick={test} disabled={busy}>Tester le modèle</button>
            {message && <span className="small">{message}</span>}
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Sources de données
// ---------------------------------------------------------------------------

const SOURCE_TYPES = [
  { value: "postgres", label: "PostgreSQL", hint: "Serveur", placeholder: "postgresql://utilisateur:motdepasse@hôte:5432/base" },
  { value: "mysql", label: "MySQL", hint: "Serveur", placeholder: "mysql://utilisateur:motdepasse@hôte:3306/base" },
  { value: "mongodb", label: "MongoDB", hint: "Serveur" },
  { value: "sqlite-file", label: "SQLite", hint: "Fichier .db" },
  { value: "mongodb-file", label: "MongoDB", hint: "Export JSON" },
];

function AddSourceDialog({ onClose, onAdded }) {
  const [type, setType] = useState("postgres");
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [uri, setUri] = useState("mongodb://localhost:27017");
  const [database, setDatabase] = useState("");
  const [file, setFile] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const spec = SOURCE_TYPES.find((t) => t.value === type);
  const isFile = type.endsWith("-file");
  const ready = isFile ? !!file : type === "mongodb" ? uri.trim() && database.trim() : url.trim();

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      let data;
      if (isFile) {
        const body = new FormData();
        body.append("kind", type === "sqlite-file" ? "sqlite" : "mongodb");
        body.append("name", name.trim());
        body.append("file", file);
        data = await api("/sources/upload", { method: "POST", body });
      } else {
        data = await api("/sources", jsonBody("POST", {
          kind: type, name: name.trim(),
          ...(type === "mongodb" ? { uri: uri.trim(), database: database.trim() } : { url: url.trim() }),
        }));
      }
      onAdded(data);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Ajouter une source" onClose={onClose}>
      <form className="form" onSubmit={submit}>
        <div className="type-grid">
          {SOURCE_TYPES.map((t) => (
            <button type="button" key={t.value} className={`type-card ${type === t.value ? "selected" : ""}`}
              onClick={() => { setType(t.value); setError(""); }} disabled={busy}>
              <b>{t.label}</b><span className="muted small">{t.hint}</span>
            </button>
          ))}
        </div>
        <label>Nom <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="Ex. Ventes" disabled={busy} /></label>
        {isFile && (
          <label>Fichier
            <input type="file" accept={type === "sqlite-file" ? ".db,.sqlite,.sqlite3" : ".json"}
              onChange={(e) => setFile(e.target.files?.[0] || null)} disabled={busy} />
          </label>
        )}
        {(type === "postgres" || type === "mysql") && (
          <label>URL de connexion
            <input type="text" value={url} onChange={(e) => setUrl(e.target.value)} placeholder={spec.placeholder} disabled={busy} />
          </label>
        )}
        {type === "mongodb" && (
          <>
            <label>URI <input type="text" value={uri} onChange={(e) => setUri(e.target.value)} disabled={busy} /></label>
            <label>Base <input type="text" value={database} onChange={(e) => setDatabase(e.target.value)} placeholder="Nom de la base" disabled={busy} /></label>
          </>
        )}
        <p className="muted small">
          {isFile ? "Le fichier est copié dans DataTalk." : "Connexion en lecture seule ; utilisez de préférence un compte qui n'a que le droit SELECT. Le mot de passe n'est jamais réaffiché."}
        </p>
        {error && <p className="error-text">{error}</p>}
        <div className="form-actions">
          <button type="button" className="btn ghost" onClick={onClose} disabled={busy}>Annuler</button>
          <button type="submit" className="btn primary" disabled={busy || !ready}>{busy ? "Connexion et analyse…" : "Ajouter"}</button>
        </div>
      </form>
    </Modal>
  );
}

function SourceRow({ source, onChanged, onError }) {
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);

  async function act(promise) {
    setBusy(true);
    try {
      const data = await promise;
      const failed = data.errors?.[source.id];
      if (failed) onError(`${source.name} : ${failed}`);
      onChanged(data);
    } catch (err) {
      onError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const noun = source.family === "sql" ? "tables" : "collections";
  return (
    <li className={`source-row ${source.enabled ? "" : "disabled"} ${source.ready ? "" : "not-ready"}`}>
      <div className="source-main">
        <span className={`kind kind-${source.kind}`}>{source.kind_label}</span>
        <div className="source-text">
          <b>{source.name}</b>
          <span className="muted small">{source.location}</span>
          {source.ready
            ? <button type="button" className="link small" onClick={() => setOpen(!open)}>{source.containers.length} {noun} {open ? "▴" : "▾"}</button>
            : <span className="error-text small">{source.error ? `Non analysée : ${source.error}` : "Analyse en attente…"}</span>}
        </div>
        <Switch checked={source.enabled} disabled={busy} label={`Activer ${source.name}`}
          onChange={(v) => act(api(`/sources/${source.id}`, jsonBody("PATCH", { enabled: v })))} />
      </div>
      {open && (
        <ul className="containers">
          {source.containers.map((c) => (
            <li key={c.name}><b>{c.name}</b> <span className="muted">· {c.fields} {source.family === "sql" ? "colonnes" : "champs"} · {c.rows ?? "?"} {source.family === "sql" ? "lignes" : "documents"}</span></li>
          ))}
        </ul>
      )}
      <div className="row-actions">
        <button type="button" className="chip" disabled={busy} onClick={() => act(api(`/sources/${source.id}/analyze`, { method: "POST" }))}>
          <Icon name="refresh" size={14} /> Réanalyser
        </button>
        <button type="button" className="chip danger" disabled={busy} onClick={() => {
          if (window.confirm(`Retirer « ${source.name} » de DataTalk ? La base elle-même n'est pas modifiée.`)) {
            act(api(`/sources/${source.id}`, { method: "DELETE" }));
          }
        }}><Icon name="trash" size={14} /> Retirer</button>
      </div>
    </li>
  );
}

function SourcesView({ sources, workspace, onChanged, onError }) {
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const active = sources.filter((s) => s.enabled && s.ready).length;

  async function reanalyzeAll() {
    setBusy(true);
    try {
      const data = await api("/analyze", { method: "POST" });
      const failed = Object.entries(data.errors || {});
      if (failed.length) onError(failed.map(([id, msg]) => `${id} : ${msg}`).join(" · "));
      onChanged(data);
    } catch (err) {
      onError(err.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Sources de données</h1>
          <p className="muted">{active} active(s) sur {sources.length}. Une source désactivée reste enregistrée mais n'est pas utilisée pour répondre.</p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn ghost" onClick={reanalyzeAll} disabled={busy}>{busy ? "Analyse…" : "Tout réanalyser"}</button>
          <button type="button" className="btn primary" onClick={() => setAdding(true)}><Icon name="plus" size={16} /> Ajouter une source</button>
        </div>
      </div>
      {workspace?.bootstrap?.running && <p className="notice">{workspace.bootstrap.message || "Préparation des sources de démonstration…"}</p>}
      {sources.length ? (
        <ul className="source-list">
          {sources.map((s) => <SourceRow key={s.id} source={s} onChanged={onChanged} onError={onError} />)}
        </ul>
      ) : (
        <div className="empty"><p>Aucune source pour l'instant.</p>
          <button type="button" className="btn primary" onClick={() => setAdding(true)}>Ajouter une première source</button></div>
      )}
      {adding && <AddSourceDialog onClose={() => setAdding(false)} onAdded={onChanged} />}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Correspondances
// ---------------------------------------------------------------------------

function SidePicker({ label, sources, schemas, value, onChange }) {
  const source = sources.find((s) => s.id === value.source);
  const containers = schemas?.[value.source]?.[source?.family === "sql" ? "tables" : "collections"] || [];
  const container = containers.find((c) => c.name === value.container);
  const keys = container ? (container.columns || container.fields || []).map((f) => f.name) : [];
  return (
    <fieldset className="side-picker">
      <legend>{label}</legend>
      <select value={value.source} onChange={(e) => onChange({ source: e.target.value, container: "", key: "" })}>
        <option value="">Source…</option>
        {sources.filter((s) => s.ready).map((s) => <option key={s.id} value={s.id}>{s.name} ({s.kind_label})</option>)}
      </select>
      <select value={value.container} disabled={!value.source} onChange={(e) => onChange({ ...value, container: e.target.value, key: "" })}>
        <option value="">Table / collection…</option>
        {containers.map((c) => <option key={c.name} value={c.name}>{c.name}</option>)}
      </select>
      <select value={value.key} disabled={!value.container} onChange={(e) => onChange({ ...value, key: e.target.value })}>
        <option value="">Clé…</option>
        {keys.map((k) => <option key={k} value={k}>{k}</option>)}
      </select>
    </fieldset>
  );
}

const NORMALIZE_LABELS = { digits: "chiffres seulement", text: "texte normalisé" };

function MappingsView({ sources, schemas, mappings, onSave }) {
  const names = useMemo(() => Object.fromEntries(sources.map((s) => [s.id, s.name])), [sources]);
  const enabled = useMemo(() => new Set(sources.filter((s) => s.enabled).map((s) => s.id)), [sources]);
  const empty = { source: "", container: "", key: "" };
  const [left, setLeft] = useState(empty);
  const [right, setRight] = useState(empty);
  const [entity, setEntity] = useState("");
  const [normalize, setNormalize] = useState("");
  const [adding, setAdding] = useState(false);
  const [filter, setFilter] = useState("all");
  const complete = left.key && right.key && left.source !== right.source;

  const side = (s) => <span className="side"><span className="muted">{names[s.source] || s.source}</span>.{s.container}.<b>{s.key}</b></span>;
  const visible = mappings.map((m, i) => ({ m, i })).filter(({ m }) => filter === "all" || m.status === filter);
  const counts = {
    suggested: mappings.filter((m) => m.status === "suggested").length,
    confirmed: mappings.filter((m) => m.status === "confirmed").length,
  };

  function setStatus(index, status) {
    onSave(mappings.map((m, i) => (i === index ? { ...m, status } : m)));
  }

  function add(event) {
    event.preventDefault();
    onSave([...mappings, { entity: entity.trim() || left.key, left, right, status: "confirmed", source: "manual",
      ...(normalize ? { normalize } : {}) }]);
    setLeft(empty);
    setRight(empty);
    setEntity("");
    setNormalize("");
    setAdding(false);
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Correspondances entre bases</h1>
          <p className="muted">Une correspondance relie la même clé dans deux bases (ex. l'identifiant client). Les propositions automatiques ne sont utilisées qu'<b>une fois confirmées</b>.</p>
        </div>
        <div className="page-actions">
          <button type="button" className="btn primary" onClick={() => setAdding(true)}><Icon name="plus" size={16} /> Ajouter</button>
        </div>
      </div>
      <div className="tabs">
        {[["all", `Toutes (${mappings.length})`], ["suggested", `À vérifier (${counts.suggested})`], ["confirmed", `Confirmées (${counts.confirmed})`], ["rejected", "Rejetées"]].map(([k, l]) => (
          <button type="button" key={k} className={`tab ${filter === k ? "active" : ""}`} onClick={() => setFilter(k)}>{l}</button>
        ))}
      </div>
      {visible.length ? (
        <ul className="mapping-list">
          {visible.map(({ m, i }) => (
            <li key={i} className={`mapping ${m.status}`}>
              <div>
                <b>{m.entity}</b> : {side(m.left)} ↔ {side(m.right)}
                {m.normalize && <span className="chip static" title="Valeurs rapprochées avant la jointure">{NORMALIZE_LABELS[m.normalize] || m.normalize}</span>}
                <div className="muted small">
                  {m.status === "suggested" ? "Proposée" : m.status === "confirmed" ? "Confirmée" : "Rejetée"}
                  {m.status === "suggested" && m.evidence && ` · ${Math.round((m.evidence.overlap || 0) * 100)} % des valeurs retrouvées${m.evidence.names_match ? ", noms proches" : ", noms différents"}`}
                  {!(enabled.has(m.left.source) && enabled.has(m.right.source)) && " · une des deux sources est désactivée"}
                </div>
              </div>
              <span className="row-actions">
                {m.status !== "confirmed" && <button type="button" className="chip" onClick={() => setStatus(i, "confirmed")}>Confirmer</button>}
                {m.status !== "rejected" && <button type="button" className="chip" onClick={() => setStatus(i, "rejected")}>Rejeter</button>}
              </span>
            </li>
          ))}
        </ul>
      ) : <p className="muted">Aucune correspondance dans cette catégorie.</p>}
      {adding && (
        <Modal title="Ajouter une correspondance" onClose={() => setAdding(false)}>
          <form className="form" onSubmit={add}>
            <SidePicker label="Base 1" sources={sources} schemas={schemas} value={left} onChange={setLeft} />
            <SidePicker label="Base 2" sources={sources} schemas={schemas} value={right} onChange={setRight} />
            <label>Entité <input type="text" value={entity} onChange={(e) => setEntity(e.target.value)} placeholder="Ex. client" /></label>
            <label>Rapprocher les valeurs
              <select value={normalize} onChange={(e) => setNormalize(e.target.value)}>
                <option value="">Non : les valeurs sont identiques dans les deux bases</option>
                <option value="digits">Chiffres seulement (bookid_12 = purchaseid_12)</option>
                <option value="text">Texte sans casse, accents ni ponctuation (Plage-du-Midi = plage du midi)</option>
              </select>
            </label>
            <div className="form-actions">
              <button type="button" className="btn ghost" onClick={() => setAdding(false)}>Annuler</button>
              <button type="submit" className="btn primary" disabled={!complete}>Ajouter et confirmer</button>
            </div>
          </form>
        </Modal>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Règles métier
// ---------------------------------------------------------------------------

function RulesView({ onError }) {
  const [rules, setRules] = useState([]);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");

  async function load() {
    try {
      setRules((await api("/business-rules")).rules || []);
    } catch (err) {
      onError(err.message);
    }
  }
  useEffect(() => {
    load();
  }, []);

  async function upload(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setMessage("");
    try {
      const body = new FormData();
      body.append("file", file);
      await api("/upload/business-rules", { method: "POST", body });
      setMessage(`✓ ${file.name} importé`);
      await load();
    } catch (err) {
      onError(err.message);
    } finally {
      setBusy(false);
      event.target.value = "";
    }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Règles métier</h1>
          <p className="muted">Définitions utilisées pour répondre (chiffre d'affaires, client actif…). Un fichier texte : une règle par ligne.</p>
        </div>
        <div className="page-actions">
          <label className="btn primary file-btn">
            <Icon name="plus" size={16} /> {busy ? "Import…" : "Importer un fichier"}
            <input type="file" accept=".txt,.md,.json" onChange={upload} disabled={busy} />
          </label>
        </div>
      </div>
      {message && <p className="notice">{message}</p>}
      {rules.length ? <ol className="rules">{rules.map((r, i) => <li key={i}>{r}</li>)}</ol>
        : <p className="muted">Aucune règle métier importée.</p>}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Barre latérale et application
// ---------------------------------------------------------------------------

function Sidebar({ open, onClose, conversations, currentId, view, onNew, onSelect, onDelete, onView, activeSources, totalSources, pendingMappings }) {
  return (
    <>
      <aside className={`sidebar ${open ? "open" : ""}`}>
        <div className="brand">
          <span className="logo">DT</span><b>DataTalk</b>
          <button type="button" className="icon-btn mobile-only" onClick={onClose} aria-label="Fermer le menu"><Icon name="x" /></button>
        </div>
        <button type="button" className="new-chat" onClick={onNew}><Icon name="plus" size={16} /> Nouvelle conversation</button>
        <nav className="history" aria-label="Conversations">
          {conversations.length > 0 && <p className="section-title">Conversations</p>}
          {conversations.map((c) => (
            <div key={c.id} className={`history-item ${view === "chat" && c.id === currentId ? "active" : ""}`}>
              <button type="button" className="history-title" onClick={() => onSelect(c.id)} title={c.title}>{c.title}</button>
              <button type="button" className="icon-btn ghost-btn" onClick={() => onDelete(c.id)} aria-label="Supprimer la conversation"><Icon name="trash" size={14} /></button>
            </div>
          ))}
        </nav>
        <nav className="side-nav" aria-label="Configuration">
          <p className="section-title">Données</p>
          <button type="button" className={`nav-item ${view === "sources" ? "active" : ""}`} onClick={() => onView("sources")}>
            <Icon name="db" /> Sources <span className="count">{activeSources}/{totalSources}</span>
          </button>
          <button type="button" className={`nav-item ${view === "mappings" ? "active" : ""}`} onClick={() => onView("mappings")}>
            <Icon name="link" /> Correspondances {pendingMappings > 0 && <span className="count warn">{pendingMappings}</span>}
          </button>
          <button type="button" className={`nav-item ${view === "rules" ? "active" : ""}`} onClick={() => onView("rules")}>
            <Icon name="book" /> Règles métier
          </button>
        </nav>
      </aside>
      {open && <div className="scrim" onClick={onClose} />}
    </>
  );
}

function App() {
  const [conversations, setConversations] = useState(loadConversations);
  const [currentId, setCurrentId] = useState(null);
  const [view, setView] = useState("chat");
  const [loadingId, setLoadingId] = useState(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [error, setError] = useState("");
  const [sources, setSources] = useState([]);
  const [mappings, setMappings] = useState([]);
  const [workspace, setWorkspace] = useState(null);
  const [schemas, setSchemas] = useState({});

  const current = conversations.find((c) => c.id === currentId) || null;
  const activeSources = sources.filter((s) => s.enabled && s.ready).length;
  const pendingMappings = mappings.filter((m) => m.status === "suggested").length;

  useEffect(() => saveConversations(conversations), [conversations]);

  function apply(data) {
    if (data?.sources) setSources(data.sources);
    if (data?.mappings) setMappings(data.mappings);
    if (data?.workspace) setWorkspace(data.workspace);
  }

  async function refresh() {
    try {
      const [data, docs] = await Promise.all([api("/sources"), api("/docs/schemas")]);
      apply(data);
      setSchemas(docs.sources || {});
    } catch (err) {
      setError(err.message);
    }
  }

  useEffect(() => {
    refresh();
  }, []);

  useEffect(() => {
    if (!workspace?.bootstrap?.running) return undefined;
    const timer = setTimeout(refresh, 3000);
    return () => clearTimeout(timer);
  }, [workspace]);

  function update(id, fn) {
    setConversations((all) => all.map((c) => (c.id === id ? fn(c) : c)));
  }

  async function send(question) {
    if (loadingId) return;
    let id = currentId;
    if (!current) {
      id = newId();
      const title = question.length > 60 ? `${question.slice(0, 57)}…` : question;
      setConversations((all) => [{ id, title, createdAt: Date.now(), messages: [] }, ...all]);
      setCurrentId(id);
    }
    setView("chat");
    update(id, (c) => ({ ...c, messages: [...c.messages, { role: "user", text: question }] }));
    setLoadingId(id);
    try {
      const result = await api("/query", jsonBody("POST", { question }));
      update(id, (c) => ({ ...c, messages: [...c.messages, { role: "assistant", result }] }));
    } catch (err) {
      update(id, (c) => ({ ...c, messages: [...c.messages, { role: "assistant", error: `Impossible d'interroger DataTalk : ${err.message}` }] }));
    } finally {
      setLoadingId(null);
    }
  }

  async function saveMappings(updated) {
    setError("");
    try {
      const data = await api("/mappings", jsonBody("PUT", { mappings: updated }));
      setMappings(data.mappings);
    } catch (err) {
      setError(`Correspondance non enregistrée : ${err.message}`);
    }
  }

  async function onSourcesChanged(data) {
    apply(data);
    try {
      setSchemas((await api("/docs/schemas")).sources || {});
    } catch {
      // sans gravité : le schéma sera rechargé au prochain changement
    }
  }

  function goto(nextView) {
    setView(nextView);
    setMenuOpen(false);
    setError("");
  }

  const titles = { sources: "Sources de données", mappings: "Correspondances", rules: "Règles métier" };

  return (
    <div className="app">
      <Sidebar open={menuOpen} onClose={() => setMenuOpen(false)} conversations={conversations} currentId={currentId}
        view={view} activeSources={activeSources} totalSources={sources.length} pendingMappings={pendingMappings}
        onNew={() => { setCurrentId(null); goto("chat"); }}
        onSelect={(id) => { setCurrentId(id); goto("chat"); }}
        onDelete={(id) => { setConversations((all) => all.filter((c) => c.id !== id)); if (id === currentId) setCurrentId(null); }}
        onView={goto} />
      <main className="main">
        <header className="topbar">
          <button type="button" className="icon-btn mobile-only" onClick={() => setMenuOpen(true)} aria-label="Ouvrir le menu"><Icon name="menu" /></button>
          <span className="topbar-title">{view === "chat" ? (current?.title || "Nouvelle conversation") : titles[view]}</span>
          <ModelPicker />
        </header>
        {error && <div className="toast" role="alert"><span>{error}</span><button type="button" className="icon-btn" onClick={() => setError("")} aria-label="Fermer"><Icon name="x" size={16} /></button></div>}
        {view === "chat" && (
          <ChatView conversation={current} loading={loadingId !== null && current?.id === loadingId}
            onSend={send} activeSources={activeSources} onOpenSources={() => goto("sources")} />
        )}
        {view === "sources" && <SourcesView sources={sources} workspace={workspace} onChanged={onSourcesChanged} onError={setError} />}
        {view === "mappings" && <MappingsView sources={sources} schemas={schemas} mappings={mappings} onSave={saveMappings} />}
        {view === "rules" && <RulesView onError={setError} />}
      </main>
    </div>
  );
}

createRoot(document.getElementById("root")).render(<App />);
