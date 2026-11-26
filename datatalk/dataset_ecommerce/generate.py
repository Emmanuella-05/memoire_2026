"""Génère la base de démonstration « MaisonNova » (e-commerce français fictif).

    python dataset_ecommerce/generate.py

Produit, de façon reproductible (graine fixe) :
  sqlite/ecommerce.db        données transactionnelles (clients, commandes, paiements, livraisons...)
  mongodb/ecommerce.json     données semi-structurées (avis, tickets SAV, sessions de navigation, fiches produits)
                             au format attendu par DataTalk : { "collection": [ {...}, ... ] }

Uniquement la bibliothèque standard Python. Toutes les personnes sont fictives.
"""

from __future__ import annotations

import json
import random
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SEED = 2026
ROOT = Path(__file__).resolve().parent
SQLITE_PATH = ROOT / "sqlite" / "ecommerce.db"
MONGO_PATH = ROOT / "mongodb" / "ecommerce.json"

N_CUSTOMERS = 12_000
N_PRODUCTS = 1_500
N_ORDERS = 42_000
START = datetime(2023, 1, 1)
END = datetime(2025, 12, 31, 23, 59)

rng = random.Random(SEED)

# ---------------------------------------------------------------------------
# Référentiels
# ---------------------------------------------------------------------------

CITIES = [  # (ville, code postal, région, poids)
    ("Paris", "75011", "Île-de-France", 22), ("Marseille", "13001", "Provence-Alpes-Côte d'Azur", 9),
    ("Lyon", "69003", "Auvergne-Rhône-Alpes", 9), ("Toulouse", "31000", "Occitanie", 6),
    ("Nice", "06000", "Provence-Alpes-Côte d'Azur", 4), ("Nantes", "44000", "Pays de la Loire", 5),
    ("Montpellier", "34000", "Occitanie", 4), ("Strasbourg", "67000", "Grand Est", 4),
    ("Bordeaux", "33000", "Nouvelle-Aquitaine", 5), ("Lille", "59000", "Hauts-de-France", 5),
    ("Rennes", "35000", "Bretagne", 4), ("Reims", "51100", "Grand Est", 2),
    ("Toulon", "83000", "Provence-Alpes-Côte d'Azur", 2), ("Saint-Étienne", "42000", "Auvergne-Rhône-Alpes", 2),
    ("Le Havre", "76600", "Normandie", 2), ("Grenoble", "38000", "Auvergne-Rhône-Alpes", 3),
    ("Dijon", "21000", "Bourgogne-Franche-Comté", 2), ("Angers", "49000", "Pays de la Loire", 2),
    ("Nîmes", "30000", "Occitanie", 1), ("Clermont-Ferrand", "63000", "Auvergne-Rhône-Alpes", 2),
    ("Tours", "37000", "Centre-Val de Loire", 2), ("Limoges", "87000", "Nouvelle-Aquitaine", 1),
    ("Amiens", "80000", "Hauts-de-France", 1), ("Metz", "57000", "Grand Est", 1),
    ("Besançon", "25000", "Bourgogne-Franche-Comté", 1), ("Perpignan", "66000", "Occitanie", 1),
    ("Orléans", "45000", "Centre-Val de Loire", 1), ("Rouen", "76000", "Normandie", 2),
    ("Caen", "14000", "Normandie", 1), ("Brest", "29200", "Bretagne", 1),
    ("Ajaccio", "20000", "Corse", 1), ("Bastia", "20200", "Corse", 1),
]
CITY_WEIGHTS = [c[3] for c in CITIES]

FIRST_F = ["Camille", "Léa", "Manon", "Chloé", "Emma", "Inès", "Sarah", "Julie", "Laura", "Marie", "Clara", "Lucie",
           "Anaïs", "Pauline", "Mathilde", "Océane", "Aïcha", "Fatou", "Nadia", "Sophie", "Élise", "Zoé", "Jade", "Louise"]
FIRST_M = ["Lucas", "Hugo", "Thomas", "Nathan", "Louis", "Gabriel", "Arthur", "Jules", "Maxime", "Antoine", "Paul",
           "Karim", "Mehdi", "Yanis", "Romain", "Julien", "Nicolas", "Kevin", "Mamadou", "Théo", "Adrien", "Léo", "Samuel"]
LAST = ["Martin", "Bernard", "Dubois", "Thomas", "Robert", "Richard", "Petit", "Durand", "Leroy", "Moreau", "Simon",
        "Laurent", "Lefebvre", "Michel", "Garcia", "David", "Bertrand", "Roux", "Vincent", "Fournier", "Morel",
        "Girard", "André", "Mercier", "Dupont", "Lambert", "Bonnet", "François", "Martinez", "Benali", "Diallo",
        "Nguyen", "Haddad", "Traoré", "Lopez", "Fontaine", "Chevalier", "Robin", "Masson", "Sanchez", "Muller"]

# catégorie -> (catégorie parente, marques, (prix min, prix max), poids kg, fragile, mots du nom)
CATEGORIES = {
    "Smartphones": ("High-Tech", ["Nokira", "Pixelo", "Galaxon"], (149, 1199), 0.2, True, ["Smartphone", "Téléphone"]),
    "Ordinateurs portables": ("High-Tech", ["Lenor", "Asura", "Dellix"], (399, 1899), 1.8, True, ["Ordinateur portable", "Ultrabook"]),
    "Casques audio": ("High-Tech", ["Sonix", "Bosel", "Jabra-X"], (29, 399), 0.3, False, ["Casque", "Écouteurs sans fil"]),
    "Télévisions": ("High-Tech", ["Vizio-F", "Lumen", "Galaxon"], (249, 1999), 14.0, True, ["Téléviseur 4K", "Smart TV"]),
    "Accessoires informatiques": ("High-Tech", ["Logix", "Rapido", "Asura"], (9, 149), 0.3, False, ["Souris", "Clavier", "Hub USB-C", "Webcam"]),
    "Petit électroménager": ("Maison", ["Moulinor", "Seba", "Krupo"], (19, 349), 3.0, True, ["Blender", "Cafetière", "Bouilloire", "Robot pâtissier"]),
    "Gros électroménager": ("Maison", ["Boschat", "Whirla", "Electra"], (299, 1499), 60.0, True, ["Lave-linge", "Réfrigérateur", "Lave-vaisselle"]),
    "Vaisselle": ("Maison", ["Arcopal", "Maison Nova", "Le Creuzet"], (9, 189), 2.0, True, ["Service de table", "Lot de verres", "Cocotte"]),
    "Literie": ("Maison", ["Dormio", "Maison Nova", "Simba-L"], (29, 899), 12.0, False, ["Matelas", "Couette", "Oreiller"]),
    "Décoration": ("Maison", ["Maison Nova", "Atmosphéra", "Bohème"], (9, 249), 2.5, True, ["Lampe", "Miroir", "Vase", "Cadre"]),
    "Meubles": ("Maison", ["Maison Nova", "Nordik", "Atelier 12"], (59, 1299), 25.0, False, ["Table basse", "Étagère", "Bureau", "Chaise"]),
    "Mode femme": ("Mode", ["Lunea", "Kiabo", "Sézane-M"], (12, 189), 0.5, False, ["Robe", "Pull", "Jean", "Veste"]),
    "Mode homme": ("Mode", ["Celio-X", "Jules&Co", "Lunea"], (12, 199), 0.6, False, ["Chemise", "Pull", "Jean", "Blouson"]),
    "Chaussures": ("Mode", ["Pas-Vite", "Nike-R", "Adidona"], (25, 179), 1.0, False, ["Baskets", "Bottines", "Sandales"]),
    "Beauté": ("Beauté & Santé", ["Floréa", "Nuxel", "Bioderma-B"], (5, 89), 0.3, True, ["Crème hydratante", "Parfum", "Sérum", "Shampoing"]),
    "Sport": ("Sport & Loisirs", ["Décatlon", "Kipsta-K", "Domyo"], (9, 699), 4.0, False, ["Tapis de yoga", "Vélo d'appartement", "Haltères", "Ballon"]),
    "Jouets": ("Sport & Loisirs", ["Lego-L", "Playmo", "Hasbra"], (9, 149), 1.0, False, ["Jeu de construction", "Peluche", "Jeu de société"]),
    "Livres": ("Culture", ["Gallimar", "Pocket-P", "Hachet"], (5, 45), 0.4, False, ["Roman", "Bande dessinée", "Livre de cuisine"]),
    "Épicerie fine": ("Épicerie", ["Maison Nova", "Terroir+", "Bonne Maman-B"], (4, 69), 1.0, True, ["Coffret thé", "Huile d'olive", "Café en grains", "Chocolats"]),
    "Jardin": ("Maison", ["Gardéna", "Truffo", "Maison Nova"], (9, 599), 8.0, False, ["Tondeuse", "Salon de jardin", "Arrosoir", "Barbecue"]),
}
COLORS = ["noir", "blanc", "gris", "bleu", "rouge", "vert", "beige", "rose"]
SIZES = ["XS", "S", "M", "L", "XL"]

CARRIERS = {  # transporteur -> (délai annoncé en jours, probabilité de retard, probabilité de casse)
    "Colissimo": (3, 0.10, 0.012),
    "Chronopost": (1, 0.05, 0.010),
    "Mondial Relay": (5, 0.14, 0.018),
    "Relais Express": (4, 0.31, 0.045),   # transporteur problématique (à découvrir dans les données)
    "DPD": (3, 0.09, 0.015),
}
WAREHOUSES = ["Lyon-Corbas", "Paris-Gonesse", "Bordeaux-Mérignac"]
PAYMENT_METHODS = ["carte_bancaire", "paypal", "apple_pay", "virement", "paiement_3x"]
PROMO_CODES = ["BIENVENUE10", "BLACKFRIDAY", "NOEL20", "SOLDES15", "FIDELITE5", "LIVRAISONOFFERTE"]


def ts(d: datetime) -> str:            # format SQLite
    return d.strftime("%Y-%m-%d %H:%M:%S")


def iso(d: datetime) -> str:           # format MongoDB (ISO 8601, chaîne)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def seasonal_weight(d: datetime) -> float:
    w = {1: 1.1, 2: 0.8, 3: 0.85, 4: 0.85, 5: 0.9, 6: 0.95, 7: 1.0, 8: 0.8, 9: 0.9, 10: 1.0, 11: 1.6, 12: 1.9}[d.month]
    if d.month == 11 and 22 <= d.day <= 30:       # Black Friday / Cyber Monday
        w *= 2.2
    if d.year == 2024:
        w *= 1.25                                  # croissance
    if d.year == 2025:
        w *= 1.45
    return w


def random_datetime(a: datetime, b: datetime) -> datetime:
    return a + timedelta(seconds=rng.randint(0, max(1, int((b - a).total_seconds()))))


def seasonal_datetime(a: datetime, b: datetime) -> datetime:
    while True:
        d = random_datetime(a, b)
        if rng.random() < seasonal_weight(d) / 4.0:
            hour = rng.choices(range(24), weights=[1, 1, 1, 1, 1, 1, 2, 3, 4, 5, 5, 6, 7, 6, 5, 5, 5, 6, 7, 9, 10, 9, 6, 3])[0]
            return d.replace(hour=hour)


def slug(text: str) -> str:
    table = str.maketrans("éèêëàâäîïôöùûüçÉ", "eeeeaaaiioouuucE")
    return "".join(ch for ch in text.translate(table).lower() if ch.isalnum() or ch == "-")


# ---------------------------------------------------------------------------
# SQLite
# ---------------------------------------------------------------------------

SCHEMA = """
CREATE TABLE categories (
    category_id      INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    parent_category  TEXT NOT NULL
);
CREATE TABLE customers (
    customer_id          TEXT PRIMARY KEY,          -- ex. CUS-000123
    first_name           TEXT NOT NULL,
    last_name            TEXT NOT NULL,
    email                TEXT NOT NULL UNIQUE,
    gender               TEXT,                      -- F / M
    birth_date           TEXT,
    city                 TEXT NOT NULL,
    postal_code          TEXT NOT NULL,
    region               TEXT NOT NULL,
    signup_date          TEXT NOT NULL,
    acquisition_channel  TEXT NOT NULL,             -- seo, publicite_sociale, parrainage, ...
    loyalty_tier         TEXT NOT NULL,             -- bronze, argent, or, platine
    newsletter_optin     INTEGER NOT NULL           -- 0 / 1
);
CREATE TABLE products (
    product_id      TEXT PRIMARY KEY,               -- ex. PRD-00042
    sku             TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    category_id     INTEGER NOT NULL REFERENCES categories(category_id),
    brand           TEXT NOT NULL,
    unit_price      REAL NOT NULL,                  -- prix de vente TTC en euros
    cost_price      REAL NOT NULL,                  -- coût d'achat HT en euros
    stock_quantity  INTEGER NOT NULL,
    weight_kg       REAL NOT NULL,
    launch_date     TEXT NOT NULL,
    is_active       INTEGER NOT NULL
);
CREATE TABLE orders (
    order_id         TEXT PRIMARY KEY,              -- ex. ORD-0001234
    customer_id      TEXT NOT NULL REFERENCES customers(customer_id),
    order_date       TEXT NOT NULL,
    status           TEXT NOT NULL,                 -- livree, expediee, en_preparation, annulee, retournee
    sales_channel    TEXT NOT NULL,                 -- site_web, app_ios, app_android
    promo_code       TEXT,
    subtotal         REAL NOT NULL,
    discount_amount  REAL NOT NULL,
    shipping_fee     REAL NOT NULL,
    total_amount     REAL NOT NULL
);
CREATE TABLE order_items (
    order_item_id  INTEGER PRIMARY KEY,
    order_id       TEXT NOT NULL REFERENCES orders(order_id),
    product_id     TEXT NOT NULL REFERENCES products(product_id),
    quantity       INTEGER NOT NULL,
    unit_price     REAL NOT NULL,
    line_total     REAL NOT NULL
);
CREATE TABLE payments (
    payment_id      TEXT PRIMARY KEY,
    order_id        TEXT NOT NULL REFERENCES orders(order_id),
    payment_method  TEXT NOT NULL,
    amount          REAL NOT NULL,
    status          TEXT NOT NULL,                  -- accepte, refuse, rembourse
    paid_at         TEXT NOT NULL
);
CREATE TABLE shipments (
    shipment_id      TEXT PRIMARY KEY,
    order_id         TEXT NOT NULL REFERENCES orders(order_id),
    carrier          TEXT NOT NULL,
    warehouse        TEXT NOT NULL,
    shipped_date     TEXT NOT NULL,
    promised_date    TEXT NOT NULL,
    delivered_date   TEXT,
    delivery_status  TEXT NOT NULL,                 -- livre_a_temps, livre_en_retard, en_transit, perdu
    delay_days       INTEGER                        -- jours de retard (0 si à temps)
);
CREATE TABLE returns (
    return_id      TEXT PRIMARY KEY,
    order_id       TEXT NOT NULL REFERENCES orders(order_id),
    product_id     TEXT NOT NULL REFERENCES products(product_id),
    return_date    TEXT NOT NULL,
    reason         TEXT NOT NULL,                   -- produit_endommage, taille_inadaptee, non_conforme, changement_avis, defectueux
    refund_amount  REAL NOT NULL,
    status         TEXT NOT NULL                    -- rembourse, refuse, en_cours
);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_orders_date ON orders(order_date);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE INDEX idx_shipments_order ON shipments(order_id);
CREATE INDEX idx_payments_order ON payments(order_id);
CREATE INDEX idx_returns_order ON returns(order_id);
"""


def build():
    SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
    MONGO_PATH.parent.mkdir(parents=True, exist_ok=True)
    SQLITE_PATH.unlink(missing_ok=True)
    db = sqlite3.connect(SQLITE_PATH)
    db.executescript(SCHEMA)

    # --- catégories
    cat_ids = {}
    for i, (name, spec) in enumerate(CATEGORIES.items(), start=1):
        cat_ids[name] = i
        db.execute("INSERT INTO categories VALUES (?,?,?)", (i, name, spec[0]))

    # --- produits
    products = []  # dict par produit (utilisé ensuite)
    cat_names = list(CATEGORIES)
    cat_pop = [6, 4, 7, 2, 7, 6, 2, 4, 3, 6, 3, 9, 7, 7, 8, 5, 5, 6, 4, 3]
    for i in range(1, N_PRODUCTS + 1):
        cat = rng.choices(cat_names, weights=cat_pop)[0]
        parent, brands, (pmin, pmax), weight, fragile, words = CATEGORIES[cat]
        brand = rng.choice(brands)
        price = round(rng.uniform(pmin, pmax) if pmax < 100 else pmin + (pmax - pmin) * rng.random() ** 1.8, 2)
        price = round(int(price) + 0.99 if price > 10 else price, 2)
        model = rng.choice(["Pro", "Lite", "Max", "Classic", "Plus", "Essentiel", "Signature", "Éco", "Premium", "Mini"])
        name = f"{rng.choice(words)} {brand} {model} {rng.randint(10, 999)}"
        pid = f"PRD-{i:05d}"
        quality = rng.betavariate(6, 2)                         # qualité cachée -> notes
        if rng.random() < 0.04:
            quality = rng.uniform(0.15, 0.4)                    # quelques produits médiocres
        p = {
            "product_id": pid, "sku": f"MN-{slug(cat)[:4].upper()}-{i:05d}", "name": name, "category": cat,
            "parent": parent, "brand": brand, "price": price, "cost": round(price * rng.uniform(0.38, 0.68) / 1.2, 2),
            "weight": round(weight * rng.uniform(0.5, 1.5), 2), "fragile": fragile, "quality": quality,
            "popularity": rng.paretovariate(1.4), "launch": random_datetime(datetime(2021, 1, 1), datetime(2025, 9, 1)),
        }
        products.append(p)
        db.execute("INSERT INTO products VALUES (?,?,?,?,?,?,?,?,?,?,?)", (
            pid, p["sku"], name, cat_ids[cat], brand, price, p["cost"], rng.choice([0, 0] + list(range(1, 400))),
            p["weight"], p["launch"].strftime("%Y-%m-%d"), 0 if rng.random() < 0.07 else 1))
    prod_by_id = {p["product_id"]: p for p in products}

    # --- clients
    customers = []
    channels = ["seo", "publicite_sociale", "google_ads", "parrainage", "newsletter", "comparateur_prix"]
    for i in range(1, N_CUSTOMERS + 1):
        gender = rng.choice("FM")
        first = rng.choice(FIRST_F if gender == "F" else FIRST_M)
        last = rng.choice(LAST)
        city, cp, region, _ = rng.choices(CITIES, weights=CITY_WEIGHTS)[0]
        signup = random_datetime(datetime(2021, 6, 1), datetime(2025, 11, 30))
        tier = rng.choices(["bronze", "argent", "or", "platine"], weights=[55, 27, 13, 5])[0]
        cid = f"CUS-{i:06d}"
        c = {"customer_id": cid, "signup": signup, "tier": tier, "city": city,
             "activity": {"bronze": 1, "argent": 2.2, "or": 4, "platine": 7}[tier] * rng.paretovariate(2.5)}
        customers.append(c)
        db.execute("INSERT INTO customers VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            cid, first, last, f"{slug(first)}.{slug(last)}{i}@exemple.fr", gender,
            random_datetime(datetime(1950, 1, 1), datetime(2006, 12, 31)).strftime("%Y-%m-%d"),
            city, cp, region, ts(signup), rng.choice(channels), tier, int(rng.random() < 0.42)))
    cust_weights = [c["activity"] for c in customers]

    # --- commandes
    pop_weights = [p["popularity"] for p in products]
    orders, items_all, shipments_all, returns_all = [], [], [], []
    item_id = 0
    # dates tirées d'abord puis triées : les numéros de commande suivent l'ordre chronologique
    drawn = []
    for c in rng.choices(customers, weights=cust_weights, k=N_ORDERS):
        drawn.append((seasonal_datetime(max(START, c["signup"]), END), c))
    drawn.sort(key=lambda x: x[0])
    for n, (odate, c) in enumerate(drawn, start=1):
        oid = f"ORD-{n:07d}"
        n_lines = rng.choices([1, 2, 3, 4, 5], weights=[50, 27, 13, 6, 4])[0]
        lines = []
        for p in {q["product_id"]: q for q in rng.choices(products, weights=pop_weights, k=n_lines)}.values():
            qty = rng.choices([1, 2, 3], weights=[85, 12, 3])[0]
            price = p["price"]
            if odate.month == 11 and 22 <= odate.day <= 30:
                price = round(price * 0.85, 2)
            item_id += 1
            lines.append((item_id, oid, p["product_id"], qty, price, round(qty * price, 2)))
        subtotal = round(sum(l[5] for l in lines), 2)
        promo = None
        if odate.month == 11 and 22 <= odate.day <= 30 and rng.random() < 0.5:
            promo = "BLACKFRIDAY"
        elif odate.month == 12 and rng.random() < 0.3:
            promo = "NOEL20"
        elif rng.random() < 0.12:
            promo = rng.choice(PROMO_CODES)
        discount = round(subtotal * {"BIENVENUE10": .10, "BLACKFRIDAY": .10, "NOEL20": .20, "SOLDES15": .15,
                                     "FIDELITE5": .05, "LIVRAISONOFFERTE": 0}.get(promo, 0), 2)
        shipping = 0.0 if subtotal >= 49 or promo == "LIVRAISONOFFERTE" or c["tier"] == "platine" else 4.99
        total = round(subtotal - discount + shipping, 2)
        age_days = (END - odate).days

        # statut, livraison
        carrier = rng.choices(list(CARRIERS), weights=[34, 14, 22, 15, 15])[0]
        promised_d, p_late, p_break = CARRIERS[carrier]
        if rng.random() < 0.035:
            status = "annulee"
        elif age_days < 2:
            status = "en_preparation"
        elif age_days < 6 and rng.random() < 0.7:
            status = "expediee"
        else:
            status = "livree"

        if status != "annulee" and status != "en_preparation":
            shipped = odate + timedelta(hours=rng.randint(4, 40))
            promised = shipped + timedelta(days=promised_d)
            heavy = any(prod_by_id[l[2]]["weight"] > 20 for l in lines)
            late = rng.random() < (p_late + (0.08 if heavy else 0) + (0.07 if odate.month == 12 else 0))
            delay = rng.choices([1, 2, 3, 4, 5, 7, 10], weights=[30, 25, 15, 10, 8, 7, 5])[0] if late else 0
            lost = rng.random() < 0.004
            if status == "expediee":
                delivered, dstatus, delay = None, "en_transit", None
            elif lost:
                delivered, dstatus, delay = None, "perdu", None
            else:
                delivered = promised + timedelta(days=delay, hours=rng.randint(-20, 6))
                dstatus = "livre_en_retard" if late else "livre_a_temps"
            shipments_all.append((f"SHP-{n:07d}", oid, carrier, rng.choice(WAREHOUSES), ts(shipped),
                                  promised.strftime("%Y-%m-%d"), ts(delivered) if delivered else None, dstatus, delay))
            # casse / retours
            fragile_lines = [l for l in lines if prod_by_id[l[2]]["fragile"]]
            broken = None
            if delivered and fragile_lines and rng.random() < p_break * 3:
                broken = rng.choice(fragile_lines)
                returns_all.append((oid, broken, "produit_endommage", delivered, c))
            elif delivered and rng.random() < 0.05:
                l = rng.choice(lines)
                p = prod_by_id[l[2]]
                reasons = ["changement_avis", "non_conforme", "defectueux"]
                if p["parent"] == "Mode":
                    reasons += ["taille_inadaptee"] * 4
                if p["quality"] < 0.45:
                    reasons += ["defectueux", "non_conforme"] * 3
                returns_all.append((oid, l, rng.choice(reasons), delivered, c))
            orders.append({"order_id": oid, "c": c, "date": odate, "lines": lines, "status": status,
                           "carrier": carrier, "late": late and status == "livree", "delay": delay or 0,
                           "delivered": delivered, "broken": broken, "total": total})
        else:
            orders.append({"order_id": oid, "c": c, "date": odate, "lines": lines, "status": status,
                           "carrier": None, "late": False, "delay": 0, "delivered": None, "broken": None, "total": total})
        orders[-1]["row"] = [oid, c["customer_id"], ts(odate), status,
                             rng.choices(["site_web", "app_ios", "app_android"], weights=[55, 25, 20])[0],
                             promo, subtotal, discount, shipping, total]
        items_all.extend(lines)

    # retours -> statut de commande
    returned_orders = set()
    returns_rows = []
    for k, (oid, line, reason, delivered, c) in enumerate(returns_all, start=1):
        rdate = delivered + timedelta(days=rng.randint(1, 20))
        status = rng.choices(["rembourse", "refuse", "en_cours"], weights=[82, 8, 10])[0]
        returns_rows.append((f"RET-{k:06d}", oid, line[2], ts(rdate), reason,
                             line[5] if status != "refuse" else 0.0, status))
        if len(orders[int(oid[4:]) - 1]["lines"]) == 1:
            returned_orders.add(oid)
    for o in orders:
        if o["order_id"] in returned_orders:
            o["row"][3] = "retournee"
            o["status"] = "retournee"

    db.executemany("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?)", [o["row"] for o in orders])
    db.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?)", items_all)
    db.executemany("INSERT INTO shipments VALUES (?,?,?,?,?,?,?,?,?)", shipments_all)
    db.executemany("INSERT INTO returns VALUES (?,?,?,?,?,?,?)", returns_rows)

    pay_rows = []
    for o in orders:
        method = rng.choices(PAYMENT_METHODS, weights=[58, 20, 10, 3, 9])[0]
        pstatus = "refuse" if o["status"] == "annulee" and rng.random() < 0.6 else (
            "rembourse" if o["status"] == "retournee" else "accepte")
        pay_rows.append((f"PAY-{o['order_id'][4:]}", o["order_id"], method, o["total"], pstatus,
                         ts(o["date"] + timedelta(seconds=rng.randint(5, 120)))))
    db.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?)", pay_rows)
    db.commit()
    db.execute("VACUUM")
    db.close()

    # -----------------------------------------------------------------------
    # MongoDB
    # -----------------------------------------------------------------------
    mongo = {
        "product_reviews": build_reviews(orders, prod_by_id),
        "support_tickets": build_tickets(orders, returns_rows, customers),
        "browsing_sessions": build_sessions(orders, customers, products),
        "product_catalog": build_catalog(products),
    }
    with MONGO_PATH.open("w", encoding="utf-8") as fh:
        json.dump(mongo, fh, ensure_ascii=False, separators=(",", ":"))

    print(f"SQLite  : {SQLITE_PATH}  ({SQLITE_PATH.stat().st_size / 1e6:.1f} Mo)")
    print(f"MongoDB : {MONGO_PATH}  ({MONGO_PATH.stat().st_size / 1e6:.1f} Mo)")
    print(f"  clients={len(customers)} produits={len(products)} commandes={len(orders)} lignes={len(items_all)} "
          f"livraisons={len(shipments_all)} retours={len(returns_rows)}")
    for k, v in mongo.items():
        print(f"  {k}={len(v)}")


# ---------------------------------------------------------------------------
# Collections MongoDB
# ---------------------------------------------------------------------------

POS = ["Très bon produit, je recommande.", "Conforme à la description.", "Excellent rapport qualité/prix.",
       "Je suis ravi(e) de mon achat.", "Finitions soignées, rien à redire.", "Produit de qualité, bien emballé.",
       "Facile à utiliser au quotidien.", "Mon deuxième achat de cette marque, toujours satisfait(e)."]
MID = ["Correct sans plus.", "Produit honnête pour le prix.", "Quelques petits défauts mais ça fait le travail.",
       "La qualité est moyenne, je m'attendais à mieux.", "Bien mais la notice est incomplète."]
NEG = ["Déçu(e), la qualité n'est pas au rendez-vous.", "Le produit ne correspond pas aux photos.",
       "Tombé en panne au bout de quelques semaines.", "Matériaux bas de gamme, je ne recommande pas.",
       "Retour demandé, produit non conforme."]
LATE = ["Livraison très en retard, aucune information du transporteur.", "Colis arrivé avec {d} jours de retard.",
        "Le suivi n'était pas à jour, j'ai attendu longtemps."]
FAST = ["Livraison rapide.", "Reçu en avance, parfait.", "Colis bien protégé et livré à temps."]
BROKEN = ["Produit arrivé cassé, carton écrasé.", "Colis abîmé, l'article était endommagé à l'arrivée."]
TITLES = {5: ["Parfait !", "Excellent", "Top", "Je recommande"], 4: ["Très bien", "Bon achat", "Satisfait(e)"],
          3: ["Moyen", "Correct", "Peut mieux faire"], 2: ["Décevant", "Bof"], 1: ["À éviter", "Très déçu(e)", "Inacceptable"]}


def build_reviews(orders, prod_by_id):
    reviews, k = [], 0
    for o in orders:
        if o["status"] not in ("livree", "retournee") or not o["delivered"]:
            continue
        for line in o["lines"]:
            if rng.random() > 0.30:
                continue
            p = prod_by_id[line[2]]
            score = p["quality"] * 5 + rng.gauss(0.4, 0.8)
            if o["late"]:
                score -= 0.6 + 0.15 * o["delay"]
            broken = o["broken"] is not None and o["broken"][2] == line[2]
            if broken:
                score -= 2.5
            rating = max(1, min(5, round(score)))
            parts = [rng.choice(POS if rating >= 4 else MID if rating == 3 else NEG)]
            if broken:
                parts.append(rng.choice(BROKEN))
            if o["late"]:
                parts.append(rng.choice(LATE).format(d=o["delay"]))
            elif rng.random() < 0.3:
                parts.append(rng.choice(FAST))
            tags = []
            if o["late"]:
                tags.append("livraison_lente")
            if broken:
                tags.append("produit_endommage")
            if rating >= 4:
                tags.append(rng.choice(["qualite", "rapport_qualite_prix", "design"]))
            if rating <= 2 and not broken:
                tags.append(rng.choice(["qualite_decevante", "non_conforme"]))
            created = o["delivered"] + timedelta(days=rng.randint(1, 25), hours=rng.randint(0, 23))
            k += 1
            doc = {
                "review_id": f"REV-{k:07d}", "product_id": p["product_id"], "customer_id": o["c"]["customer_id"],
                "order_id": o["order_id"], "rating": rating, "title": rng.choice(TITLES[rating]),
                "comment": " ".join(parts), "verified_purchase": True,
                "helpful_votes": int(rng.paretovariate(1.6)) - 1, "tags": tags, "created_at": iso(created),
            }
            if rng.random() < 0.12:
                doc["photos"] = [f"https://cdn.maisonnova.example/reviews/{doc['review_id']}-{i}.jpg"
                                 for i in range(1, rng.randint(2, 4))]
            if rating <= 2 and rng.random() < 0.6:
                doc["merchant_reply"] = {
                    "text": "Nous sommes désolés pour cette expérience. Notre service client vous contacte pour trouver une solution.",
                    "replied_at": iso(created + timedelta(hours=rng.randint(2, 72))),
                }
            reviews.append(doc)
    return reviews


FOLLOW_UPS = ["Nous revenons vers vous : le dossier est toujours en cours de traitement.",
              "Nous avons transmis votre demande au service concerné, merci de votre patience.",
              "Votre dossier est désormais clôturé. N'hésitez pas à nous recontacter si besoin.",
              "Un geste commercial de 10 € a été ajouté à votre compte fidélité."]
AGENTS = ["Sophie (SAV)", "Karim (SAV)", "Julie (SAV)", "Thomas (SAV)", "Aminata (SAV)", "Bot NovaAssist"]
TICKET_TEXT = {
    "retard_livraison": ("Bonjour, ma commande {o} devait arriver le {p} et je ne l'ai toujours pas reçue. Pouvez-vous m'aider ?",
                         "Nous avons relancé le transporteur {c}. Votre colis devrait être livré sous 48 h."),
    "produit_endommage": ("Bonjour, j'ai reçu ma commande {o} mais l'article est endommagé (photos jointes).",
                          "Toutes nos excuses. Un échange ou un remboursement vous est proposé, une étiquette retour vous a été envoyée."),
    "produit_non_conforme": ("Le produit reçu dans la commande {o} ne correspond pas à la description du site.",
                             "Merci pour votre retour, nous lançons une procédure de retour gratuite."),
    "remboursement": ("J'ai retourné un article de la commande {o} il y a deux semaines, quand serai-je remboursé(e) ?",
                      "Votre remboursement a été validé, il apparaîtra sur votre compte sous 3 à 5 jours ouvrés."),
    "paiement": ("Mon paiement pour la commande {o} a été débité deux fois.",
                 "Nous avons vérifié : le second débit est une pré-autorisation qui sera annulée automatiquement."),
    "compte": ("Je n'arrive plus à me connecter à mon compte, le lien de réinitialisation ne fonctionne pas.",
               "Nous avons réinitialisé votre accès, un nouveau lien vient de vous être envoyé."),
    "question_produit": ("Bonjour, ce produit est-il compatible avec mon équipement actuel ?",
                         "Oui, il est compatible. N'hésitez pas si vous avez d'autres questions."),
}


def build_tickets(orders, returns_rows, customers):
    tickets, k = [], 0
    ret_by_order = {}
    for r in returns_rows:
        ret_by_order.setdefault(r[1], []).append(r)

    def make(category, cust_id, created, order=None):
        nonlocal k
        k += 1
        q, a = TICKET_TEXT[category]
        fmt = {"o": order["order_id"] if order else "", "c": (order or {}).get("carrier") or "",
               "p": (order["date"] + timedelta(days=4)).strftime("%d/%m/%Y") if order else ""}
        channel = rng.choices(["email", "chat", "telephone", "formulaire"], weights=[35, 35, 15, 15])[0]
        msgs = [{"from": "client", "sent_at": iso(created), "text": q.format(**fmt)}]
        t = created
        for turn in range(rng.choices([1, 2, 3], weights=[60, 30, 10])[0]):
            t += timedelta(hours=rng.uniform(0.2, 30))
            text = a.format(**fmt) if turn == 0 else rng.choice(FOLLOW_UPS)
            msgs.append({"from": "agent", "author": rng.choice(AGENTS), "sent_at": iso(t), "text": text})
            if rng.random() < 0.35:
                t += timedelta(hours=rng.uniform(1, 20))
                msgs.append({"from": "client", "sent_at": iso(t),
                             "text": rng.choice(["Merci pour votre réponse.", "Toujours rien reçu, c'est inadmissible.",
                                                 "D'accord, j'attends.", "Parfait, merci beaucoup !"])})
        open_ = created > END - timedelta(days=10) and rng.random() < 0.6
        doc = {
            "ticket_id": f"TCK-{k:06d}", "customer_id": cust_id, "category": category, "channel": channel,
            "priority": "haute" if category in ("produit_endommage", "paiement") else rng.choice(["normale", "normale", "basse", "haute"]),
            "status": "ouvert" if open_ else rng.choices(["resolu", "ferme_sans_suite"], weights=[90, 10])[0],
            "created_at": iso(created), "messages": msgs,
            "first_response_minutes": int((datetime.fromisoformat(msgs[1]["sent_at"][:-1]) - created).total_seconds() // 60),
        }
        if order:
            doc["order_id"] = order["order_id"]
        if not open_:
            doc["closed_at"] = iso(t + timedelta(hours=rng.uniform(1, 48)))
            if rng.random() < 0.55:
                base = 4.2 if category in ("compte", "question_produit") else 3.4
                doc["satisfaction_score"] = max(1, min(5, round(rng.gauss(base, 1.1))))
        if category == "produit_endommage":
            doc["attachments"] = [{"type": "photo", "url": f"https://cdn.maisonnova.example/sav/{doc['ticket_id']}.jpg"}]
        tickets.append(doc)

    for o in orders:
        cid = o["c"]["customer_id"]
        if o["late"] and rng.random() < 0.30 + 0.05 * o["delay"]:
            make("retard_livraison", cid, o["date"] + timedelta(days=CARRIERS[o["carrier"]][0] + 1 + rng.random() * 3), o)
        for r in ret_by_order.get(o["order_id"], []):
            rdate = datetime.fromisoformat(r[3])
            if r[4] == "produit_endommage" and rng.random() < 0.85:
                make("produit_endommage", cid, rdate - timedelta(hours=rng.randint(1, 20)), o)
            elif r[4] in ("non_conforme", "defectueux") and rng.random() < 0.5:
                make("produit_non_conforme", cid, rdate - timedelta(hours=rng.randint(1, 30)), o)
            if r[6] == "en_cours" or rng.random() < 0.08:
                make("remboursement", cid, rdate + timedelta(days=rng.randint(5, 15)), o)
        if rng.random() < 0.012:
            make("paiement", cid, o["date"] + timedelta(hours=rng.randint(1, 48)), o)
        if rng.random() < 0.015:
            make("question_produit", cid, o["date"] - timedelta(days=rng.randint(1, 10)))
    for c in rng.sample(customers, 500):
        make("compte", c["customer_id"], random_datetime(max(START, c["signup"]), END))
    tickets.sort(key=lambda d: d["created_at"])
    for i, d in enumerate(tickets, start=1):     # numérotation chronologique
        d["ticket_id"] = f"TCK-{i:06d}"
    return tickets


def build_sessions(orders, customers, products):
    sessions, k = [], 0
    searches = ["robe été", "casque bluetooth", "cafetière", "matelas 140x190", "baskets", "lampe salon",
                "smartphone pas cher", "cadeau noël", "tapis de yoga", "lave-linge", "jouet 6 ans", "parfum"]
    sources = ["direct", "recherche_google", "instagram", "facebook", "tiktok", "email", "comparateur"]

    def device():
        t = rng.choices(["mobile", "desktop", "tablette"], weights=[62, 31, 7])[0]
        os_ = {"mobile": ["iOS", "Android"], "desktop": ["Windows", "macOS", "Linux"], "tablette": ["iPadOS", "Android"]}[t]
        return {"type": t, "os": rng.choice(os_), "browser": rng.choice(["Chrome", "Safari", "Firefox", "Edge", "App"])}

    def session(cust_id, start, viewed, order=None):
        nonlocal k
        k += 1
        t = start
        events = []
        if rng.random() < 0.5:
            events.append({"type": "search", "query": rng.choice(searches), "at": iso(t)})
        for pid in viewed:
            t += timedelta(seconds=rng.randint(10, 240))
            events.append({"type": "view_product", "product_id": pid, "at": iso(t)})
        added = viewed if order else [p for p in viewed if rng.random() < 0.25]
        for pid in added:
            t += timedelta(seconds=rng.randint(5, 60))
            events.append({"type": "add_to_cart", "product_id": pid, "at": iso(t)})
        if order:
            t += timedelta(seconds=rng.randint(30, 300))
            events.append({"type": "checkout", "order_id": order["order_id"], "at": iso(t)})
        src = rng.choices(sources, weights=[25, 30, 12, 8, 7, 10, 8])[0]
        doc = {
            "session_id": f"SES-{k:07d}", "customer_id": cust_id, "started_at": iso(start),
            "duration_seconds": int((t - start).total_seconds()) + rng.randint(5, 90),
            "device": device(), "traffic_source": src, "events": events,
            "converted": order is not None, "cart_abandoned": bool(added) and order is None,
        }
        if src in ("instagram", "facebook", "tiktok", "email"):
            doc["utm_campaign"] = rng.choice(["soldes_hiver", "black_friday", "noel", "rentree", "printemps", "fidelite"])
        if order:
            doc["order_id"] = order["order_id"]
        sessions.append(doc)

    for o in orders:
        if rng.random() < 0.05:
            pids = [l[2] for l in o["lines"]]
            session(o["c"]["customer_id"], o["date"] - timedelta(minutes=rng.randint(3, 40)), pids, o)
    for _ in range(26_000):
        c = rng.choice(customers)
        session(c["customer_id"], seasonal_datetime(max(START, c["signup"]), END),
                [p["product_id"] for p in rng.sample(products, rng.randint(1, 4))])
    sessions.sort(key=lambda d: d["started_at"])
    for i, d in enumerate(sessions, start=1):
        d["session_id"] = f"SES-{i:07d}"
    return sessions


def build_catalog(products):
    docs = []
    for p in products:
        cat, parent = p["category"], p["parent"]
        attrs: dict = {}
        variants = None
        if parent == "High-Tech":
            attrs = {"garantie_mois": rng.choice([12, 24, 36]), "connectivite": rng.sample(["Wi-Fi", "Bluetooth", "USB-C", "5G", "HDMI", "NFC"], 2)}
            if cat in ("Smartphones", "Ordinateurs portables"):
                attrs |= {"stockage_go": rng.choice([64, 128, 256, 512, 1024]), "ram_go": rng.choice([4, 8, 12, 16, 32]),
                          "ecran_pouces": round(rng.uniform(6, 16.5), 1), "autonomie_heures": rng.randint(8, 24)}
            if cat == "Télévisions":
                attrs |= {"taille_pouces": rng.choice([43, 50, 55, 65, 75]), "resolution": "4K UHD", "hdr": rng.choice(["HDR10", "Dolby Vision"])}
            variants = [{"couleur": c, "stock": rng.randint(0, 200)} for c in rng.sample(["noir", "blanc", "gris", "bleu"], 2)]
        elif parent == "Mode":
            attrs = {"matiere": rng.choice(["coton bio", "polyester recyclé", "lin", "laine", "denim", "cuir"]),
                     "coupe": rng.choice(["slim", "regular", "oversize"]), "entretien": "lavage 30°C"}
            sizes = [str(s) for s in range(36, 46)] if cat == "Chaussures" else SIZES
            variants = [{"couleur": c, "taille": s, "stock": rng.randint(0, 60)}
                        for c in rng.sample(COLORS, 2) for s in sizes]
        elif cat in ("Petit électroménager", "Gros électroménager"):
            attrs = {"puissance_w": rng.choice([800, 1200, 1500, 2000, 2400]), "classe_energie": rng.choice("ABCDE"),
                     "garantie_mois": 24, "niveau_sonore_db": rng.randint(38, 70)}
        elif cat in ("Meubles", "Literie", "Décoration", "Jardin"):
            attrs = {"dimensions_cm": {"l": rng.randint(20, 200), "p": rng.randint(20, 120), "h": rng.randint(5, 200)},
                     "matiere": rng.choice(["chêne massif", "métal", "rotin", "mousse mémoire de forme", "verre", "pin"]),
                     "montage_requis": rng.random() < 0.6}
        elif cat == "Beauté":
            attrs = {"contenance_ml": rng.choice([30, 50, 100, 200, 400]), "type_peau": rng.choice(["toutes", "sèche", "grasse", "sensible"]),
                     "bio": rng.random() < 0.4, "vegan": rng.random() < 0.3}
        elif cat == "Livres":
            attrs = {"auteur": f"{rng.choice(FIRST_F + FIRST_M)} {rng.choice(LAST)}", "pages": rng.randint(90, 800),
                     "editeur": p["brand"], "format": rng.choice(["poche", "broché", "relié"])}
        elif cat == "Épicerie fine":
            attrs = {"origine": rng.choice(["France", "Italie", "Espagne", "Japon", "Colombie"]), "bio": rng.random() < 0.5,
                     "poids_g": rng.choice([100, 250, 500, 1000]), "allergenes": rng.sample(["lait", "fruits à coque", "soja", "gluten"], rng.randint(0, 2))}
        else:
            attrs = {"age_minimum": rng.choice([3, 6, 8, 12, 14])} if cat == "Jouets" else {"niveau": rng.choice(["débutant", "intermédiaire", "expert"])}
        doc = {
            "product_id": p["product_id"], "name": p["name"], "brand": p["brand"],
            "category_path": [parent, cat],
            "description": f"{p['name']} : un produit {p['brand']} sélectionné par Maison Nova pour sa fiabilité.",
            "attributes": attrs, "fragile": p["fragile"],
            "seo": {"slug": slug(p["name"].replace(" ", "-")), "keywords": [slug(cat), slug(p["brand"])]},
            "images": [f"https://cdn.maisonnova.example/products/{p['product_id']}-{i}.jpg" for i in range(1, rng.randint(2, 6))],
            "updated_at": iso(random_datetime(datetime(2025, 1, 1), END)),
        }
        if variants:
            doc["variants"] = variants
        docs.append(doc)
    return docs


if __name__ == "__main__":
    build()
