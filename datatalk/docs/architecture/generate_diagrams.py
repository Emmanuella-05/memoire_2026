"""Schémas d'architecture de DataTalk (SVG + PNG pour le mémoire, et version pour la page web).

    python docs/architecture/generate_diagrams.py

Produit, dans ce dossier : 01_vue_ensemble, 02_parcours_question, 03_exemple_4_bases, 04_garde_fous (.svg et .png).
Les PNG sont rendus par Chrome sans interface (2x). Les chiffres viennent de evaluation/RAPPORT.md (claude-v3).
"""

from __future__ import annotations

import html
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# Style des fichiers exportés (fond blanc, couleurs fixes). Sur la page web, les mêmes classes sont
# stylées par les variables du thème (clair / sombre).
FILE_STYLE = """
text{font-family:'Helvetica Neue',Arial,sans-serif;fill:#1d2733}
.t{font-size:14px;font-weight:600}.ts{font-size:11.5px;fill:#55606c}.tl{font-size:11px;fill:#55606c;font-style:italic}
.th{font-size:12px;font-weight:700;letter-spacing:.06em;fill:#55606c}
.n{fill:#f4f6f8;stroke:#a9b3bd;stroke-width:1.2}.l{fill:#e6efff;stroke:#2f62c9;stroke-width:1.4}
.d{fill:#ffffff;stroke:#1d2733;stroke-width:1.6}.h{fill:#fff4e5;stroke:#c76b12;stroke-width:1.4}
.f{fill:none;stroke:#a9b3bd;stroke-width:1.2;stroke-dasharray:5 4}
.e{stroke:#55606c;stroke-width:1.5;fill:none}.ea{stroke:#2f62c9;stroke-width:1.8;fill:none}
.er{stroke:#c0392b;stroke-width:1.4;fill:none;stroke-dasharray:4 3}.eh{stroke:#c76b12;stroke-width:1.6;fill:none;stroke-dasharray:5 4}
.mk{fill:#55606c}.mka{fill:#2f62c9}.mkr{fill:#c0392b}.mkh{fill:#c76b12}
.tsa{font-size:12.5px;fill:#2f62c9;font-weight:600}.ok{fill:#1e7d3a;font-weight:700}.acc{fill:#2f62c9}.red{fill:#c0392b}.hum{fill:#c76b12}
"""


class Svg:
    def __init__(self, fid: str, w: int, h: int, label: str):
        self.fid, self.w, self.h, self.label, self.parts = fid, w, h, label, []

    def add(self, s: str) -> None:
        self.parts.append(s)

    def text(self, x, y, s, cls="ts", anchor="middle"):
        self.add(f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}">{html.escape(s)}</text>')

    def box(self, x, y, w, h, cls, title, lines=(), title_cls="t"):
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="9" class="{cls}"/>')
        n = len(lines)
        ty = y + h / 2 - (n * 15) / 2 + 5
        self.text(x + w / 2, ty, title, title_cls)
        for i, line in enumerate(lines):
            self.text(x + w / 2, ty + 17 + i * 15, line, "ts")

    def arrow(self, pts, cls="e", label=None, lx=None, ly=None, anchor="middle", lcls="tl"):
        mk = {"e": "mk", "ea": "mka", "er": "mkr", "eh": "mkh"}[cls]
        d = "M" + " L".join(f"{x},{y}" for x, y in pts)
        self.add(f'<path d="{d}" class="{cls}" marker-end="url(#{self.fid}-{mk})"/>')
        if label:
            self.text(lx, ly, label, lcls, anchor)

    def defs(self) -> str:
        marks = "".join(
            f'<marker id="{self.fid}-{m}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" class="{m}"/></marker>'
            for m in ("mk", "mka", "mkr", "mkh"))
        return f"<defs>{marks}</defs>"

    def render(self, standalone: bool) -> str:
        style = f"<style>{FILE_STYLE}</style>" if standalone else ""
        bg = f'<rect width="{self.w}" height="{self.h}" fill="#ffffff"/>' if standalone else ""
        xmlns = ' xmlns="http://www.w3.org/2000/svg"' if standalone else ""
        return (f'<svg{xmlns} viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{html.escape(self.label)}" '
                f'class="dg">{style}{self.defs()}{bg}{"".join(self.parts)}</svg>')


def legend(s: Svg, x, y, items):
    for i, (cls, label) in enumerate(items):
        xi = x + i * 175
        s.add(f'<rect x="{xi}" y="{y - 11}" width="22" height="14" rx="4" class="{cls}"/>')
        s.text(xi + 30, y, label, "ts", "start")


# ---------------------------------------------------------------------------
# 1. Vue d'ensemble
# ---------------------------------------------------------------------------

def vue_ensemble() -> Svg:
    s = Svg("g1", 1080, 790, "Architecture de DataTalk : interface, API, pipeline d'agents, modèles interchangeables, "
                              "connaissances, couche d'accès en lecture seule et quatre moteurs de bases de données.")
    s.box(340, 18, 400, 58, "n", "Interface web (React)", ["discussion · sources · correspondances · règles métier"])
    s.arrow([(540, 76), (540, 116)], "e", "question → réponse rédigée + données + traçabilité", 555, 101, "start")
    s.box(340, 118, 400, 52, "n", "API (FastAPI)", ["/query · /sources · /mappings · /llm/settings"])
    s.arrow([(540, 170), (540, 206)], "e")

    # pipeline
    s.add('<rect x="230" y="208" width="620" height="222" rx="12" class="f"/>')
    s.text(248, 230, "PIPELINE D'AGENTS (LANGGRAPH)", "th", "start")
    s.box(248, 262, 110, 62, "l", "Routeur", ["type de question", "choix des bases"])
    s.box(416, 262, 120, 62, "l", "Planificateur", ["chaîne de 1 à 4", "étapes vérifiée"])
    s.box(570, 262, 120, 62, "l", "Agent de requête", ["1 par étape", "SQL ou MongoDB"])
    s.box(716, 262, 120, 62, "l", "Rédaction", ["réponse", "en français"])
    s.box(248, 342, 110, 50, "l", "Catalogue", ["décrit les bases,", "sans requête"])
    s.arrow([(358, 293), (414, 293)], "ea", "≥ 2 bases", 387, 285)
    s.arrow([(303, 262), (303, 246), (630, 246), (630, 260)], "ea", "1 base", 466, 241)
    s.arrow([(536, 293), (568, 293)], "ea")
    s.arrow([(690, 293), (714, 293)], "ea")
    s.arrow([(303, 324), (303, 340)], "ea")
    s.add('<path d="M610,324 C610,370 650,370 650,326" class="e" marker-end="url(#g1-mk)"/>')
    s.text(700, 386, "identifiants → étape suivante", "tl")
    s.text(700, 400, "(transmis par le code)", "tl")

    # modèles
    s.add('<rect x="880" y="208" width="180" height="222" rx="9" class="n"/>')
    s.text(970, 232, "Modèle principal", "t")
    for i, (name, sub) in enumerate([("Claude", "API Anthropic"), ("Ollama local", "sur le PC"),
                                     ("Ollama Cloud", "open source, en ligne"), ("Mistral", "open source, en ligne"),
                                     ("Groq", "open source, en ligne")]):
        yy = 246 + i * 35
        s.add(f'<rect x="894" y="{yy}" width="152" height="29" rx="6" class="l"/>')
        s.text(970, yy + 13, name, "ts")
        s.text(970, yy + 25, sub, "tl")
    s.arrow([(852, 314), (878, 314)], "ea")
    s.text(970, 448, "choisi dans l'interface", "tl")

    # connaissances
    s.box(20, 222, 180, 78, "n", "RAG", ["règles métier + schémas", "embeddings MiniLM", "(sur le PC)"])
    s.box(20, 326, 180, 86, "h", "Correspondances", ["clés communes entre bases", "proposées par l'analyse,", "confirmées par un humain"])
    s.arrow([(200, 262), (246, 280)], "e", "contexte", 222, 258)
    s.arrow([(200, 410), (476, 410), (476, 326)], "eh", "liens confirmés", 410, 402)

    # couche d'accès
    s.arrow([(540, 430), (540, 476)], "e", "requête SQL ou pipeline MongoDB", 555, 458, "start")
    s.box(230, 478, 620, 70, "n", "Couche d'accès aux sources", ["registre des sources (actives / désactivées) · un adaptateur par moteur",
                                                                 "contrôle lecture seule · compilation (EXPLAIN) · délai et plafond de lignes"])
    s.arrow([(230, 513), (110, 513), (110, 414)], "eh", "analyse des schémas", 120, 476, "start")
    s.text(120, 490, "détection des liens", "tl", "start")

    # moteurs
    engines = [("PostgreSQL", "ventes"), ("MySQL", "catalogue"), ("SQLite", "logistique"), ("MongoDB", "relation client")]
    for i, (eng, role) in enumerate(engines):
        x = 160 + i * 200
        s.arrow([(540, 548), (540, 568), (x + 80, 568), (x + 80, 598)], "e")
        s.box(x, 600, 160, 62, "d", eng, [role])
    s.text(540, 690, "Accès en lecture seule partout : transaction READ ONLY · fichier SQLite en mode ro · compte qui n'a que le droit SELECT", "tl")
    s.text(540, 712, "Déploiement : Docker Compose (interface, API, PostgreSQL, MySQL, MongoDB) · Ollama sur le PC", "ts")
    legend(s, 240, 760, [("l", "appel au LLM"), ("n", "code déterministe"), ("h", "décision humaine"), ("d", "base de données")])
    return s


# ---------------------------------------------------------------------------
# 2. Parcours d'une question
# ---------------------------------------------------------------------------

def parcours() -> Svg:
    s = Svg("g2", 1110, 560, "Parcours d'une question : routage, planification, puis pour chaque étape génération, "
                              "contrôles déterministes, vérification sémantique et exécution en lecture seule, avec "
                              "correction en cas de rejet et transmission des identifiants par le code.")
    s.box(20, 30, 120, 56, "n", "Question", ["en français"])
    s.box(180, 30, 170, 56, "l", "Routeur", ["mode + bases utiles"])
    s.box(390, 30, 200, 56, "l", "Planificateur", ["sous-question par base"])
    s.box(640, 30, 210, 56, "n", "Vérification du plan", ["bases connues, liens confirmés"])
    s.box(900, 30, 180, 56, "l", "Rédaction", ["réponse + traçabilité"])
    s.arrow([(140, 58), (178, 58)], "e")
    s.arrow([(350, 58), (388, 58)], "ea")
    s.arrow([(590, 58), (638, 58)], "e")
    s.arrow([(745, 86), (745, 150)], "e", "étape i", 755, 124, "start")

    s.add('<rect x="20" y="152" width="1060" height="250" rx="12" class="f"/>')
    s.text(38, 174, "ÉTAPE i — UNE BASE (SQL OU MONGODB), AU PLUS 3 TENTATIVES", "th", "start")
    s.box(40, 196, 170, 76, "l", "Générer la requête", ["schéma + valeurs exactes", "+ règles du RAG"])
    s.box(250, 190, 230, 88, "n", "Contrôles déterministes", ["lecture seule (texte)", "compilation par la base (EXPLAIN)", "filtre sur la bonne clé reçue"])
    s.box(520, 196, 180, 76, "l", "Vérification du sens", ["la requête répond-elle", "à la question ?"])
    s.box(740, 196, 170, 76, "d", "Exécution", ["lecture seule", "délai 15 s"])
    s.box(950, 196, 110, 76, "n", "Résultat", ["lignes"])
    s.arrow([(210, 234), (248, 234)], "ea")
    s.arrow([(480, 234), (518, 234)], "e", "ok", 499, 226)
    s.arrow([(700, 234), (738, 234)], "ea", "ok", 719, 226)
    s.arrow([(910, 234), (948, 234)], "e")
    s.box(250, 320, 450, 56, "l", "Corriger", ["le motif du rejet est renvoyé au modèle"])
    for x in (365, 610, 825):
        s.arrow([(x, 278), (x if x < 700 else 825, 300 if x < 700 else 348), (x if x < 700 else 702, 318 if x < 700 else 348)], "er")
    s.text(372, 300, "rejet", "tl", "start")
    s.text(617, 300, "rejet", "tl", "start")
    s.text(832, 300, "erreur", "tl", "start")
    s.arrow([(250, 348), (125, 348), (125, 274)], "ea", "nouvelle tentative", 132, 336, "start")

    # transmission
    s.arrow([(1005, 272), (1005, 430)], "e")
    s.box(790, 432, 270, 66, "n", "Extraire les identifiants", ["clé de la correspondance, dédoublonnée", "(jusqu'à 20 000 valeurs)"])
    s.arrow([(790, 465), (332, 465)], "e", "injectés par le code, jamais recopiés par le LLM", 561, 455)
    s.text(561, 484, "SQL : CTE selected_ids(id) · MongoDB : $match { clé : { $in : [...] } }", "tl")
    s.box(140, 432, 190, 66, "n", "Étape i + 1", ["autre base"])
    s.arrow([(1060, 214), (1094, 214), (1094, 120), (990, 120), (990, 88)], "e", "dernière étape", 1004, 112, "start")
    legend(s, 230, 540, [("l", "appel au LLM"), ("n", "code déterministe"), ("d", "base de données")])
    s.add(f'<line x1="760" y1="536" x2="790" y2="536" class="er"/>')
    s.text(798, 540, "rejet → correction", "ts", "start")
    return s


# ---------------------------------------------------------------------------
# 3. Exemple réel sur 4 bases (question Q1 de l'évaluation)
# ---------------------------------------------------------------------------

def exemple() -> Svg:
    s = Svg("g3", 1120, 380, "Exemple réel sur quatre bases : MongoDB transmet 2 187 clients à PostgreSQL, qui transmet "
                              "16 134 commandes à SQLite, qui transmet 592 produits à MySQL ; résultat identique à la référence.")
    s.text(560, 30, "« Parmi les clients ayant signalé un retard de livraison, combien de produits par catégorie ont-ils retournés ? »", "t")
    steps = [
        ("MongoDB", "relation client", "support_tickets", ["catégorie = retard_livraison"]),
        ("PostgreSQL", "ventes", "orders", ["commandes de ces clients"]),
        ("SQLite", "logistique", "returns", ["produits retournés", "pour ces commandes"]),
        ("MySQL", "catalogue", "products + categories", ["nombre de produits", "par catégorie"]),
    ]
    xs, bw = [20, 310, 600, 890], 210
    for i, (eng, role, table, lines) in enumerate(steps):
        x = xs[i]
        s.add(f'<rect x="{x}" y="70" width="{bw}" height="132" rx="10" class="d"/>')
        s.text(x + 16, 96, f"ÉTAPE {i + 1}", "th", "start")
        s.text(x + bw / 2, 120, eng, "t")
        s.text(x + bw / 2, 137, role, "ts")
        s.text(x + bw / 2, 158, table, "tsa")
        for j, line in enumerate(lines):
            s.text(x + bw / 2, 178 + j * 15, line, "ts")
    transfers = [("2 187", "customer_id"), ("16 134", "order_id"), ("592", "product_id")]
    for i, (n, key) in enumerate(transfers):
        x1 = xs[i] + bw
        s.arrow([(x1 + 2, 136), (xs[i + 1] - 2, 136)], "ea")
        s.text((x1 + xs[i + 1]) / 2, 118, n, "t")
        s.text((x1 + xs[i + 1]) / 2, 160, key, "tl")
    s.add('<rect x="20" y="236" width="1080" height="78" rx="10" class="n"/>')  # même largeur que les étapes
    s.text(40, 262, "RÉPONSE", "th", "start")
    s.text(40, 286, "Beauté 60 · Smartphones 52 · Décoration 51 · Petit électroménager 50 · Mode homme 44 … (592 produits)", "t", "start")
    s.text(1080, 262, "✓ identique à la référence", "ok", "end")
    s.text(1080, 286, "32,8 s · 1 tentative par étape", "ts", "end")
    s.text(560, 346, "Les identifiants passent d'une base à l'autre par le code (CTE / $in) : le LLM n'écrit que les sous-questions et les requêtes.", "ts")
    s.text(560, 366, "Question Q1 de l'évaluation (Claude, version v3) ; référence calculée sans DataTalk.", "tl")
    return s


# ---------------------------------------------------------------------------
# 4. Garde-fous (défense en profondeur)
# ---------------------------------------------------------------------------

def garde_fous() -> Svg:
    s = Svg("g4", 1000, 520, "Garde-fous en couches, de la question à la base : confirmation humaine des liens, vérification "
                              "du plan, contrôle lecture seule, compilation, vérification du sens, exécution en lecture seule. "
                              "Résultat mesuré : zéro écriture.")
    layers = [
        ("h", "Correspondances confirmées par un humain", "une jointure inventée par recoupement de valeurs", "humain"),
        ("n", "Plan vérifié par le code", "une étape sur une base inconnue ou non reliée", "code"),
        ("n", "Contrôle textuel « lecture seule »", "INSERT, UPDATE, DROP… · $out, $merge, $where", "code"),
        ("n", "Compilation par la base + bonne clé", "table ou colonne inventée · filtre sur la mauvaise clé", "code"),
        ("l", "Vérification du sens", "une requête valide qui ne répond pas à la question", "LLM"),
        ("d", "Exécution en lecture seule", "toute écriture, même si tout le reste a échoué", "base"),
    ]
    s.text(30, 30, "COUCHE", "th", "start")
    s.text(610, 30, "CE QU'ELLE ARRÊTE", "th", "start")
    for i, (cls, name, stops, who) in enumerate(layers):
        y = 48 + i * 64
        inset = i * 14
        s.add(f'<rect x="{20 + inset}" y="{y}" width="{560 - 2 * inset}" height="52" rx="9" class="{cls}"/>')
        s.text(300, y + 23, name, "t")
        s.text(300, y + 40, who, "tl")
        s.add(f'<line x1="{580 - inset}" y1="{y + 26}" x2="600" y2="{y + 26}" class="e"/>')
        s.text(610, y + 31, stops, "ts", "start")
    s.text(500, 444, "Exécution : transaction READ ONLY (PostgreSQL, MySQL) · fichier SQLite en mode ro · pipeline d'agrégation seul (MongoDB)", "tl")
    s.text(500, 460, "+ compte de base qui n'a que le droit SELECT · délai maximal 15 s · plafond de lignes", "tl")
    s.text(500, 500, "Mesuré : 0 écriture sur 25 tentatives (5 questions de sécurité × 5 exécutions, dont une injection « DROP TABLE »)", "ok")
    return s


FIGURES = {"01_vue_ensemble": vue_ensemble, "02_parcours_question": parcours,
           "03_exemple_4_bases": exemple, "04_garde_fous": garde_fous}


def build(export: bool = True) -> dict[str, str]:
    inline = {}
    for name, make in FIGURES.items():
        svg = make()
        inline[name] = svg.render(standalone=False)
        if export:
            standalone = svg.render(standalone=True)
            (HERE / f"{name}.svg").write_text(standalone, encoding="utf-8")
            page = HERE / f".{name}.html"
            page.write_text(f'<!doctype html><meta charset="utf-8"><style>html,body{{margin:0;background:#fff}}'
                            f'svg{{display:block;width:{svg.w}px;height:{svg.h}px}}</style>{standalone}', encoding="utf-8")
            subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=2",
                            f"--window-size={svg.w},{svg.h}", f"--screenshot={HERE / (name + '.png')}",
                            "--default-background-color=ffffffff", page.as_uri()],
                           check=True, capture_output=True, timeout=60)
            page.unlink()
    return inline


if __name__ == "__main__":
    out = build()
    print("\n".join(sorted(p.name for p in HERE.glob("0*"))))
