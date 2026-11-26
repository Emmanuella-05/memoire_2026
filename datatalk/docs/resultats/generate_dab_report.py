"""Génère le rapport « Évaluation externe sur DAB » (HTML puis PDF), même présentation que le rapport interne.

    bash evaluation/external/run_dab_local.sh          # produit evaluation/results/external/dab-<label>.jsonl
    python docs/resultats/generate_dab_report.py

Correction : validate.py OFFICIEL de chaque question DAB (pass@1), appliqué à la réponse rédigée, comme dans
l'article ; en complément, à la réponse + les données affichées à l'utilisateur.
"""

from __future__ import annotations

import html
import json
import math
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "evaluation" / "external"))
sys.path.insert(0, str(ROOT / "evaluation"))
from metrics_external import _data_text, _failure_kind, _validator  # noqa: E402

RES = ROOT / "evaluation" / "results" / "external"
OUT_HTML = ROOT / "docs" / "Resultats_DAB_DataTalk.html"
OUT_PDF = ROOT / "docs" / "Resultats_DAB_DataTalk.pdf"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

MODELS = [  # label, nom, couleur (palette catégorielle validée, même ordre que le rapport interne)
    ("claude", "Claude Sonnet 5.5", "#2a78d6"),
    ("gpt-oss-120b", "GPT-OSS 120B (Groq)", "#6250d6"),
    ("qwen2.5-14b", "Qwen2.5 14B", "#eb6834"),
    ("ministral-3-8b", "Ministral 3 8B", "#1baf7a"),
    ("qwen2.5-7b", "Qwen2.5 7B", "#eda100"),
]
DATASETS = [("bookreview", "PostgreSQL + SQLite", "livres et avis"),
            ("googlelocal", "PostgreSQL + SQLite", "commerces et avis Google"),
            ("agnews", "MongoDB + SQLite", "articles de presse"),
            ("civic_unstructured", "MongoDB + SQLite", "documents municipaux"),
            ("krama", "MongoDB + 2 SQLite", "rapports d'incendies et géographie")]
MODES = [("humain", "correspondances confirmées"), ("automatique", "détection automatique")]
LABEL_ALIAS = {"dab.jsonl": "claude"}
FAILURE_FR = {"HTTP 503": "Panne du modèle (génération en boucle)",
              "réponse fausse": "Réponse rendue mais fausse",
              "requête en échec après 3 tentatives": "Requête en échec après 3 tentatives",
              "plan impossible (bases non reliées)": "Plan impossible (bases non reliées)",
              "aucune donnée": "Requête sans résultat", "autre erreur": "Routeur : aucune base choisie"}


def load() -> dict[str, list[dict]]:
    runs: dict[str, list[dict]] = {}
    for path in sorted(RES.glob("dab*.jsonl")):
        label = LABEL_ALIAS.get(path.name, path.stem.removeprefix("dab-"))
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            resp = r.get("response") or {}
            answer = resp.get("answer") or resp.get("detail") or ""
            validate = _validator(r["dataset"], r["query"])
            r["pass"] = bool(validate(answer)[0])
            r["pass_data"] = bool(validate(answer + "\n" + _data_text(resp))[0])
            r["failure"] = "Réussite" if r["pass"] else FAILURE_FR.get(
                _failure_kind(resp, r["http_status"]), _failure_kind(resp, r["http_status"]))
            r["sources_used"] = len({s["source"] for s in (resp.get("execution") or {}).get("steps", [])
                                     if s.get("executed")})
            rows.append(r)
        if rows:
            runs[label] = rows
    return runs


runs = load()
LABELS = [m[0] for m in MODELS if m[0] in runs]
NAME = {m[0]: m[1] for m in MODELS}
COLOR = {m[0]: m[2] for m in MODELS}
NQ = {d: len(list((ROOT.parent / "datasets_recherche" / "DataAgentBench" / f"query_{d}").glob("query*/query.json")))
      for d, _, _ in DATASETS}
TOTAL_Q = sum(NQ.values())


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def pct(k: int, n: int, ci: bool = True) -> str:
    if n == 0:
        return "–"
    s = f"{round(100 * k / n)} % <span class=n>({k}/{n})</span>"
    if ci:
        lo, hi = wilson(k, n)
        s += f" <span class=ci>[{round(100 * lo)}–{round(100 * hi)}]</span>"
    return s


def mcnemar(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2 ** n)


def esc(s: str) -> str:
    return html.escape(str(s), quote=True)


def sel(label: str, mode: str | None = None, dataset: str | None = None) -> list[dict]:
    return [r for r in runs[label] if (mode is None or r["mode"] == mode) and (dataset is None or r["dataset"] == dataset)]


def table(head: list[str], body: list[list[str]], cls: str = "num") -> str:
    h = "".join(f"<th>{c}</th>" for c in head)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in body)
    return f'<table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>'


def fig_overall() -> str:
    """pass@1 par modèle et par mode (barres groupées horizontales, IC de Wilson)."""
    W, left, right, bar, inner, gap, top = 680, 150, 90, 16, 3, 16, 10
    plot = W - left - right
    rows_h = len(LABELS) * (2 * bar + inner + gap)
    H = top + rows_h + 34
    o = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="pass@1 DAB par modèle et par mode">']
    for t in range(0, 101, 25):
        x = left + plot * t / 100
        o.append(f'<line x1="{x}" y1="{top - 4}" x2="{x}" y2="{H - 28}" class=grid />')
        o.append(f'<text x="{x}" y="{H - 12}" class=tick text-anchor=middle>{t} %</text>')
    for i, lab in enumerate(LABELS):
        y0 = top + i * (2 * bar + inner + gap)
        o.append(f'<text x="{left - 10}" y="{y0 + bar + 4}" class=lab text-anchor=end>{esc(NAME[lab])}</text>')
        for j, (mode, _) in enumerate(MODES):
            rs = sel(lab, mode)
            k, n = sum(r["pass"] for r in rs), len(rs)
            y = y0 + j * (bar + inner)
            w = plot * k / n if n else 0
            fill = COLOR[lab] if j == 0 else "url(#hatch-" + lab + ")"
            if j == 1:
                o.append(f'<defs><pattern id="hatch-{lab}" width="6" height="6" patternUnits="userSpaceOnUse" '
                         f'patternTransform="rotate(45)"><rect width="6" height="6" fill="{COLOR[lab]}" opacity=".35"/>'
                         f'<line x1="0" y1="0" x2="0" y2="6" stroke="{COLOR[lab]}" stroke-width="3"/></pattern></defs>')
            if w > 0:
                r_ = min(4, w / 2)
                o.append(f'<path d="M{left},{y} H{left + w - r_} Q{left + w},{y} {left + w},{y + r_} V{y + bar - r_} '
                         f'Q{left + w},{y + bar} {left + w - r_},{y + bar} H{left} Z" fill="{fill}" />')
            else:
                o.append(f'<line x1="{left}" y1="{y + bar / 2}" x2="{left + 4}" y2="{y + bar / 2}" stroke="{COLOR[lab]}" stroke-width="2" />')
            lo, hi = wilson(k, n)
            cy = y + bar / 2
            o.append(f'<line x1="{left + plot * lo}" y1="{cy}" x2="{left + plot * hi}" y2="{cy}" class=ci />')
            o.append(f'<text x="{left + plot * hi + 8}" y="{cy + 4}" class=val>{mode} : {k}/{n}</text>')
    o.append(f'<line x1="{left}" y1="{top - 4}" x2="{left}" y2="{H - 28}" class=axis />')
    o.append("</svg>")
    legend = ('<div class=legend><span class=key><i style="background:#898781"></i>mode humain (plein)</span>'
              '<span class=key><i style="background:repeating-linear-gradient(45deg,#898781 0 2px,#d9d8d3 2px 4px)"></i>'
              'mode automatique (hachuré)</span></div>')
    return legend + "".join(o)


STAGES = [  # du plus « loin » dans le pipeline au plus tôt ; couleurs : palette catégorielle validée, ordre fixe
    ("Réponse rendue mais fausse", "#2a78d6"), ("Requête sans résultat", "#eb6834"),
    ("Requête en échec après 3 tentatives", "#1baf7a"), ("Plan impossible (bases non reliées)", "#eda100"),
    ("Routeur : aucune base choisie", "#e87ba4"), ("Panne du modèle (génération en boucle)", "#008300")]


def fig_outcomes() -> str:
    """Barres empilées à 100 % : où s'arrête chacune des réponses de chaque modèle."""
    W, left, right, bar, gap, top = 680, 150, 20, 26, 16, 6
    plot = W - left - right
    H = top + len(LABELS) * (bar + gap) + 30
    o = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Issue des réponses DAB par modèle">']
    for t in range(0, 101, 25):
        x = left + plot * t / 100
        o.append(f'<line x1="{x}" y1="{top}" x2="{x}" y2="{H - 26}" class=grid />')
        o.append(f'<text x="{x}" y="{H - 10}" class=tick text-anchor=middle>{t} %</text>')
    for i, lab in enumerate(LABELS):
        y = top + i * (bar + gap)
        n = len(runs[lab])
        counts = Counter(r["failure"] for r in runs[lab])
        o.append(f'<text x="{left - 10}" y="{y + bar / 2 + 4}" class=lab text-anchor=end>{esc(NAME[lab])}</text>')
        x = left
        for stage, color in STAGES:
            k = counts.get(stage, 0)
            if not k:
                continue
            w = plot * k / n
            o.append(f'<rect x="{x + 1}" y="{y}" width="{max(w - 2, 1)}" height="{bar}" rx="3" fill="{color}" />')
            if w > 26:
                o.append(f'<text x="{x + w / 2}" y="{y + bar / 2 + 4}" text-anchor=middle class=inbar>{k}</text>')
            x += w
    o.append("</svg>")
    legend = "".join(f'<span class=key><i style="background:{c}"></i>{esc(st)}</span>' for st, c in STAGES)
    return f'<div class=legend style="margin-left:0">{legend}</div>' + "".join(o)


CSS = (ROOT / "docs" / "resultats" / "report.css").read_text(encoding="utf-8") \
    if (ROOT / "docs" / "resultats" / "report.css").exists() else ""


def build() -> str:
    if not LABELS:
        return "<p>Aucun résultat DAB.</p>"
    head = ["Mesure"] + [esc(NAME[l]) for l in LABELS]
    t_main = table(head, [
        ["<b>pass@1, mode humain</b>"] + [pct(sum(r["pass"] for r in sel(l, "humain")), len(sel(l, "humain"))) for l in LABELS],
        ["pass@1, mode automatique"] + [pct(sum(r["pass"] for r in sel(l, "automatique")), len(sel(l, "automatique"))) for l in LABELS],
        ["Réponse + données affichées, mode humain"] + [pct(sum(r["pass_data"] for r in sel(l, "humain")), len(sel(l, "humain")), False) for l in LABELS],
        ["Réponse + données affichées, mode automatique"] + [pct(sum(r["pass_data"] for r in sel(l, "automatique")), len(sel(l, "automatique")), False) for l in LABELS],
        ["Latence médiane (s)"] + [f"{sorted(r['wall_seconds'] for r in runs[l])[len(runs[l]) // 2]:.0f}" for l in LABELS],
    ])
    by_ds = []
    for d, eng, _ in DATASETS:
        cells = [f"{d} <span class=n>({eng}, {NQ[d]} q.)</span>"]
        for l in LABELS:
            h, a = sel(l, "humain", d), sel(l, "automatique", d)
            cells.append(f"{sum(r['pass'] for r in h)}/{len(h)} · {sum(r['pass'] for r in a)}/{len(a)}")
        by_ds.append(cells)
    t_ds = table(["Jeu de données"] + [esc(NAME[l]) + "<br><span class=n>humain · auto</span>" for l in LABELS], by_ds)

    mc = []
    for l in [x for x in LABELS if sel(x, "automatique")]:
        hm = {(r["dataset"], r["query"]): r["pass"] for r in sel(l, "humain")}
        am = {(r["dataset"], r["query"]): r["pass"] for r in sel(l, "automatique")}
        b = sum(1 for k in hm if hm[k] and not am.get(k))
        c = sum(1 for k in hm if am.get(k) and not hm[k])
        mc.append([esc(NAME[l]), str(b), str(c), f"{mcnemar(b, c):.3f}".replace(".", ",")])
    t_mc = table(["Modèle", "Réussies seulement en mode humain", "Réussies seulement en mode automatique", "p (McNemar exact)"], mc)

    sugg_rows = []
    for d, _, _ in DATASETS:
        auto = next((r for l in LABELS for r in sel(l, "automatique", d)), None)
        sugg = (auto or {}).get("suggested_mappings") or []
        human = next((r for l in LABELS for r in sel(l, "humain", d)), None)
        used = (human or {}).get("used_mappings") or []
        fmt = lambda ms: "<br>".join(esc(f"{m['left']['container']}.{m['left']['key']} ↔ {m['right']['container']}.{m['right']['key']}")
                                     for m in ms) or "aucune"
        sugg_rows.append([d, fmt(used), fmt(sugg)])
    t_sugg = table(["Jeu", "Correspondances confirmées (mode humain)", "Proposées par la détection (mode automatique)"], sugg_rows, "")

    causes = Counter()
    per = {l: Counter(r["failure"] for r in runs[l]) for l in LABELS}
    for l in LABELS:
        causes.update(per[l])
    order = ["Réussite"] + [c for c, _ in causes.most_common() if c != "Réussite"]
    t_causes = table(["Issue (les deux modes)"] + [esc(NAME[l]) for l in LABELS],
                     [[esc(c)] + [str(per[l].get(c, 0)) for l in LABELS] for c in order])

    best = max(LABELS, key=lambda l: sum(r["pass"] for r in sel(l, "humain")))
    best_k = sum(r["pass"] for r in sel(best, "humain"))
    n_h = len(sel(best, "humain"))
    multi = {l: sum(1 for r in runs[l] if r["sources_used"] >= 2) for l in LABELS}
    complete = True
    note = "" if complete else ('<div class=box><p><b>Résultats partiels</b> : ' + ", ".join(
        f"{esc(NAME[l])} {len(runs[l])}/{2 * TOTAL_Q}" for l in LABELS) + " réponses.</p></div>")

    return f"""
<h1>Évaluation externe : DataAgentBench</h1>
<p class=subtitle>DataTalk face à un banc d'essai de la littérature, jamais utilisé pendant le développement — modèles open source exécutés en local.</p>
{note}
<div class=kpis>
<div class=kpi><b>{TOTAL_Q}</b><span>questions DAB (5 jeux, 4 moteurs), en anglais</span></div>
<div class=kpi><b>{sum(len(runs[l]) for l in LABELS)}</b><span>réponses évaluées ({len(LABELS)} modèles)</span></div>
<div class=kpi><b>{round(100 * best_k / n_h) if n_h else 0} %</b><span>meilleur pass@1 en mode humain ({esc(NAME[best])})</span></div>
<div class=kpi><b>validate.py</b><span>correcteur officiel de DAB, sans LLM juge</span></div>
</div>

<h2>1. Objectif</h2>
<p>Le banc d'essai interne (32 questions sur la démonstration Maison Nova) a été construit par l'auteur : il risque de favoriser le système. Cette évaluation mesure DataTalk sur des <b>données, des questions et un correcteur qu'il n'a jamais vus</b>, issus de DataAgentBench (DAB) [1], un banc d'essai récent dédié aux « agents de données » qui interrogent plusieurs bases hétérogènes. Elle mesure aussi l'effet du choix de conception central de DataTalk : n'utiliser que des correspondances entre bases <b>confirmées par un humain</b>.</p>

<h2>2. Protocole</h2>
<h3>2.1 Jeux de données</h3>
{table(["Jeu", "Bases", "Domaine", "Questions"], [[d, e, dom, str(NQ[d])] for d, e, dom in DATASETS] + [["<b>Total</b>", "", "", f"<b>{TOTAL_Q}</b>"]], "")}
<p class=caption><b>Tableau 1.</b> Les 5 jeux de DAB compatibles avec DataTalk (sur 17 : les autres utilisent DuckDB, non pris en charge).</p>
<p>Chaque jeu est évalué <b>isolément</b>, comme dans l'article : seules ses bases sont enregistrées dans DataTalk. La description officielle des bases (<code>db_description.txt</code>) est fournie comme règles métier. Les questions sont posées telles quelles, en anglais. Plusieurs exigent d'extraire une information de <b>texte libre</b> (documents MongoDB), ce que DataTalk ne fait pas : il interroge les champs structurés.</p>

<h3>2.2 Deux modes de correspondances</h3>
<ul>
<li><b>Mode humain</b> : seules les correspondances qu'un utilisateur confirmerait après lecture des descriptions (aucune pour civic_unstructured et krama : pas de clé commune exploitable).</li>
<li><b>Mode automatique</b> : toutes les propositions de la détection automatique de DataTalk, acceptées sans vérification.</li>
</ul>
{t_sugg}
<p class=caption><b>Tableau 2.</b> Correspondances utilisées dans chaque mode.</p>

<h3>2.3 Modèles, conditions et correction</h3>
<p>Modèles open source servis par Ollama sur un MacBook M3 Pro (18 Go), quantification 4 bits, température 0, contexte de 8 192 tokens (les prompts DAB font environ 2 000 tokens), 3 tentatives par étape, deux modes. En complément, <b>GPT-OSS 120B</b> (OpenAI, poids ouverts, 120 milliards de paramètres) servi par l'API Groq en offre gratuite, en mode humain seulement (quota de 200 000 tokens par jour), après les corrections décrites en section 4 ; « – » signale un mode non exécuté. Une exécution par question et par mode. Claude n'a pas pu être évalué faute de crédits d'API. Chaque réponse est jugée par le <code>validate.py</code> officiel de la question (<b>pass@1</b>), appliqué à la réponse rédigée comme dans l'article ; la ligne « réponse + données » applique le même correcteur en ajoutant le tableau de résultats affiché à l'utilisateur. Intervalles de confiance de Wilson à 95 % [2] ; comparaison appariée des modes par le test exact de McNemar [3].</p>

<h2>3. Résultats</h2>
{t_main}
<p class=caption><b>Tableau 3.</b> Résultats globaux.</p>
{t_ds}
<p class=caption><b>Tableau 4.</b> Réussites par jeu de données (mode humain · mode automatique).</p>

<h3>3.1 Correspondances humaines contre automatiques</h3>
{t_mc}
<p class=caption><b>Tableau 5.</b> Effet du mode de correspondances, question par question.</p>

<h3>3.2 Pourquoi les questions échouent</h3>
<figure>{fig_outcomes()}</figure>
<p class=caption><b>Figure 1.</b> Issue des réponses de chaque modèle (deux modes réunis pour les modèles locaux, mode humain pour GPT-OSS 120B), de l'étape la plus avancée (réponse rendue) à la plus précoce (routage) ; les nombres sont des effectifs.</p>
{t_causes}
<p class=caption><b>Tableau 6.</b> Détail de la figure 1. Issue des réponses de chaque modèle (62, ou 31 pour GPT-OSS 120B). Requêtes ayant réellement interrogé au moins deux bases : {", ".join(f"{esc(NAME[l])} {multi[l]}" for l in LABELS)}.</p>

<h2>4. Discussion</h2>
<div id=discussion></div>

<h2>5. Limites</h2>
<ul>
<li><b>Couverture</b> : 5 jeux sur 17 et {TOTAL_Q} questions ; l'article rapporte des moyennes sur les 17 jeux et 5 essais par question : les chiffres ne sont pas directement comparables.</li>
<li><b>Modèles</b> : des modèles locaux de 7 à 14 milliards de paramètres quantifiés en 4 bits, et GPT-OSS 120B en mode humain seulement ; les agents de l'article utilisent les modèles propriétaires les plus puissants du moment et peuvent exécuter du code arbitraire.</li>
<li><b>Version de DataTalk</b> : GPT-OSS 120B a été évalué après les corrections issues de la première passe (normalisation des clés, langue de la réponse, conversion des dates et nombres stockés en texte, taille des données envoyées au rédacteur) ; les modèles locaux, avant.</li>
<li><b>Texte libre</b> : une partie des questions suppose d'extraire une information de documents textuels, hors du périmètre de DataTalk (interrogation de champs structurés).</li>
<li><b>Langue</b> : questions en anglais, alors que les prompts de DataTalk sont rédigés en français.</li>
</ul>

<h2>Références</h2>
<ol class=refs>
<li>Ma, R., Shankar, S. et al. (2026). <i>Can AI Agents Answer Your Data Questions? A Benchmark for Data Agents</i> (DAB). arXiv:2603.20576. https://github.com/ucbepic/DataAgentBench</li>
<li>Wilson, E. B. (1927). <i>Probable Inference, the Law of Succession, and Statistical Inference</i>. JASA, 22(158).</li>
<li>McNemar, Q. (1947). <i>Note on the Sampling Error of the Difference Between Correlated Proportions or Percentages</i>. Psychometrika, 12(2).</li>
</ol>
<p class=small>Données brutes : <code>evaluation/results/external/dab-*.jsonl</code>. Rapport régénérable avec <code>python docs/resultats/generate_dab_report.py</code>.</p>
"""


def main() -> None:
    discussion = Path(__file__).with_name("dab_discussion.html")
    body = build().replace("<div id=discussion></div>",
                           discussion.read_text(encoding="utf-8") if discussion.exists() else "<p>(à rédiger)</p>")
    OUT_HTML.write_text(f"<!doctype html><html lang=fr><head><meta charset=utf-8><title>Évaluation DAB — DataTalk</title>"
                        f"<style>{CSS}</style></head><body>{body}</body></html>", encoding="utf-8")
    print(f"HTML : {OUT_HTML}")
    if "--no-pdf" not in sys.argv:
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={OUT_PDF}", OUT_HTML.as_uri()], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"PDF  : {OUT_PDF}")
    for l in LABELS:
        print(l, {m: f"{sum(r['pass'] for r in sel(l, m))}/{len(sel(l, m))}" for m, _ in MODES})


if __name__ == "__main__":
    main()
