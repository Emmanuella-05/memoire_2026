"""Analyse des noms de colonnes et de champs : mots, singulier, synonymes,
« ressemble à une clé ». Utilisé par la documentation des schémas et par la
détection des correspondances entre bases."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

GENERIC_TOKENS = {"id", "ids", "key", "ref", "reference", "code", "uuid", "guid",
                  "number", "num", "no", "pk", "fk", "idx"}
KEY_LIKE_TOKENS = GENERIC_TOKENS | {"email", "sku", "isbn", "slug", "username", "login", "matricule"}
# Types qui ne sont jamais des clés de jointure (montants, dates, booléens, binaires)
NON_KEY_TYPES = ("BLOB", "BYTEA", "BINARY", "REAL", "FLOA", "DOUB", "NUMERIC", "DECIMAL",
                 "DATE", "TIME", "BOOL", "JSON")
# Types texte : candidats aux listes de valeurs exactes (colonnes catégorielles)
TEXT_TYPES = ("CHAR", "TEXT", "CLOB", "ENUM", "STRING")

# Mêmes entités, noms différents (français / anglais) : « client_id » d'un côté et « customer_id »
# de l'autre désignent la même entité. Liste volontairement prudente : pas de mot ambigu
# (account, item, article...), car une fausse équivalence créerait une fausse correspondance.
ENTITY_SYNONYMS = [
    ("customer", "client", "acheteur", "buyer", "consommateur", "consumer"),
    ("product", "produit"),
    ("order", "commande", "achat", "purchase"),
    ("user", "utilisateur", "membre", "member"),
    ("review", "avis", "avi", "commentaire"),
    ("supplier", "fournisseur", "vendor", "vendeur", "seller"),
    ("employee", "employe", "salarie"),
    ("invoice", "facture"),
    ("payment", "paiement", "reglement"),
    ("delivery", "livraison", "shipment", "expedition"),
    ("category", "categorie"),
    ("store", "magasin", "boutique", "shop"),
    ("producer", "producteur", "farmer", "agriculteur"),
]
_CANONICAL = {word: group[0] for group in ENTITY_SYNONYMS for word in group}


def tokens(name: str) -> list[str]:
    name = unicodedata.normalize("NFKD", name)                       # « employé » -> « employe »
    name = "".join(c for c in name if not unicodedata.combining(c))
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [t for t in re.split(r"[^A-Za-z0-9]+", name.lower()) if t]


def singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def signature(field: str, container: str) -> set[str]:
    """Mots significatifs d'un champ ; si le champ est générique (id, code...),
    on emprunte le nom de la table/collection (customers.id -> {customer})."""
    def canon(token: str) -> str:
        word = singular(token)
        return _CANONICAL.get(word, word)

    sig = {canon(t) for t in tokens(field) if t not in GENERIC_TOKENS}
    if not sig:
        sig = {canon(t) for t in tokens(container) if t not in GENERIC_TOKENS}
    return sig


def key_like(field: str) -> bool:
    return any(t in KEY_LIKE_TOKENS for t in tokens(field))


def short(value: Any) -> Any:
    return value[:40] + "…" if isinstance(value, str) and len(value) > 40 else value
