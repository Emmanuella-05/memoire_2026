"""Charge les 11 bases de TEND dans le MongoDB de Docker (bases « tend_<db_id> »), en flux.

    python evaluation/external/tend_load.py [db_id ...]

Les fichiers de TEND sont UN objet JSON par base, {"collection": [documents...]}, jusqu'à 2,4 Go :
trop gros pour json.load sur un PC de 18 Go. Ce script les lit directement dans mongodb_data.zip (sans
décompresser), découpe le flux document par document et l'envoie à mongoimport (une ligne JSON par
document). Bibliothèque standard uniquement ; aucun code des données n'est exécuté.
"""

from __future__ import annotations

import codecs
import json
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]                 # memoire_2026-second/
ZIP = ROOT / "datasets_recherche" / "TEND" / "mongodb_data.zip"
COMPOSE_DIR = ROOT / "datatalk"
CHUNK = 1 << 20
DBS = ["california_schools", "card_games", "codebase_community", "debit_card_specializing", "european_football_2",
       "financial", "formula_1", "student_club", "superhero", "thrombosis_prediction", "toxicology"]


class Stream:
    """Lecture incrémentale d'un objet JSON {"clé": [objets...], ...} : jamais tout en mémoire."""

    def __init__(self, raw) -> None:
        self.raw = raw
        self.dec = codecs.getincrementaldecoder("utf-8")()
        self.buf, self.pos, self.eof = "", 0, False
        self.json = json.JSONDecoder()

    def _more(self) -> bool:
        data = self.raw.read(CHUNK)
        if not data:
            self.eof = True
            self.buf += self.dec.decode(b"", final=True)
            return False
        self.buf = self.buf[self.pos:] + self.dec.decode(data)
        self.pos = 0
        return True

    def _ws(self) -> None:
        while True:
            while self.pos < len(self.buf) and self.buf[self.pos] in " \t\r\n":
                self.pos += 1
            if self.pos < len(self.buf) or not self._more():
                return

    def peek(self) -> str:
        self._ws()
        return self.buf[self.pos] if self.pos < len(self.buf) else ""

    def expect(self, ch: str) -> None:
        if self.peek() != ch:
            raise ValueError(f"attendu {ch!r}, trouvé {self.peek()!r}")
        self.pos += 1

    def value(self):
        self._ws()
        while True:
            try:
                obj, end = self.json.raw_decode(self.buf, self.pos)
                if end == len(self.buf) and not self.eof:      # peut-être tronqué : on relit plus loin
                    raise json.JSONDecodeError("fin de tampon", self.buf, end)
                self.pos = end
                return obj
            except json.JSONDecodeError:
                if not self._more():
                    raise

    def collections(self):
        """Produit (nom de collection, itérateur de documents)."""
        self.expect("{")
        while self.peek() != "}":
            if self.peek() == ",":
                self.pos += 1
            name = self.value()
            self.expect(":")
            self.expect("[")
            yield name, self._docs()
        self.pos += 1

    def _docs(self):
        while True:
            ch = self.peek()
            if ch == "]":
                self.pos += 1
                return
            if ch == ",":
                self.pos += 1
                continue
            yield self.value()


def load(db_id: str) -> None:
    with zipfile.ZipFile(ZIP) as zf, zf.open(f"mongodb_data/{db_id}.json") as raw:
        for name, docs in Stream(raw).collections():
            proc = subprocess.Popen(
                ["docker", "compose", "exec", "-T", "mongo", "mongoimport", "--quiet", "--db", f"tend_{db_id}",
                 "--collection", name, "--drop", "--numInsertionWorkers", "2"],
                cwd=COMPOSE_DIR, stdin=subprocess.PIPE, text=True)
            n = 0
            for doc in docs:
                proc.stdin.write(json.dumps(doc, ensure_ascii=False) + "\n")
                n += 1
            proc.stdin.close()
            code = proc.wait()
            print(f"  tend_{db_id}.{name} : {n} documents{'' if code == 0 else f'  ERREUR mongoimport ({code})'}",
                  flush=True)


if __name__ == "__main__":
    for db in (sys.argv[1:] or DBS):
        print(f"== {db}", flush=True)
        load(db)
