# Maison Nova — base de démonstration e-commerce (SQLite, PostgreSQL, MySQL, MongoDB)

**Maison Nova** est un site e-commerce français **fictif** (high-tech, maison, mode, beauté, sport…), actif du
1er janvier 2023 au 31 décembre 2025. Ses données sont réparties comme dans une vraie entreprise :

- **SQLite** contient les données **transactionnelles** : structurées, liées par des clés, au format stable (clients,
  commandes, paiements, livraisons, retours). C'est ce que gèrent un ERP ou un back-office.
- **MongoDB** contient les données **semi-structurées** : documents imbriqués, champs variables, texte libre (avis,
  conversations du SAV, parcours de navigation, fiches produits dont les attributs changent selon la catégorie). Ce sont
  des données qu'une table relationnelle représente mal.

Toutes les données sont générées par [generate.py](generate.py) (graine fixe, donc toujours identiques). Les personnes,
les e-mails et les marques sont fictifs.

| | Fichier | Taille | Contenu |
|---|---|---|---|
| SQLite | [sqlite/ecommerce.db](sqlite/ecommerce.db) | ≈ 28 Mo | 8 tables, ≈ 260 000 lignes |
| MongoDB | [mongodb/ecommerce.json](mongodb/ecommerce.json) | ≈ 29 Mo | 4 collections, ≈ 58 000 documents |

---

## 0. La démo DataTalk : les mêmes données réparties sur 4 bases

Pour la démo multi-bases, [split_sources.py](split_sources.py) répartit les 8 tables SQL sur trois moteurs différents,
comme dans une entreprise où chaque service a son propre outil. MongoDB ne change pas.

| Base | Service | Tables / collections | Fichier de chargement | Dans Docker |
|---|---|---|---|---|
| **PostgreSQL** `ventes` | Ventes | customers, orders, order_items, payments | [postgres/init.sql](postgres/init.sql) | `postgres`, port 5433 sur le PC |
| **MySQL** `catalogue` | Catalogue | categories, products | [mysql/init.sql](mysql/init.sql) | `mysql`, port 3307 sur le PC |
| **SQLite** `logistique.db` | Logistique | shipments, returns | [sqlite/logistique.db](sqlite/logistique.db) | fichier lu sur place |
| **MongoDB** `ecommerce` | Relation client | product_reviews, support_tickets, browsing_sessions, product_catalog | [mongodb/ecommerce.json](mongodb/ecommerce.json) | `mongo`, port 27017 |

Chaque moteur a ses vrais types : `TIMESTAMP` et `NUMERIC` dans PostgreSQL, `DATETIME`, `DECIMAL` et `TINYINT(1)`
dans MySQL, du texte dans SQLite. Les différences de dialecte SQL sont donc réellement mises à l'épreuve. PostgreSQL et
MySQL ont un utilisateur **`datatalk_ro`** (mot de passe `datatalk_ro`) qui n'a que le droit `SELECT` : c'est lui que
DataTalk utilise.

Les liens entre les bases (13 correspondances, déjà confirmées) sont dans
[correspondances_demo.json](correspondances_demo.json) :

```
 PostgreSQL ventes                 SQLite logistique              MySQL catalogue
 customers.customer_id ─┐          shipments.order_id ◄─┐         products.product_id ◄──────┐
 orders.order_id ───────┼──────────► returns.order_id   │         ▲                          │
 order_items.product_id ┼──────────────────────────────────────────┘ returns.product_id ─────┤
                        │                                │                                    │
 MongoDB ecommerce      ▼                                │                                    │
 support_tickets.customer_id / order_id ─────────────────┘                                    │
 product_reviews.customer_id / order_id / product_id ─────────────────────────────────────────┤
 browsing_sessions.customer_id        product_catalog.product_id ─────────────────────────────┘
```

---

## 1. Version tout-en-un (une SQLite + un MongoDB) et ses liens

```
                 SQLite (transactions)                               MongoDB (documents)
 ┌────────────┐      ┌──────────────┐      ┌────────────┐
 │ categories │◄─────│   products   │◄─────│order_items │      product_catalog  ◄── product_id
 └────────────┘      └──────┬───────┘      └─────┬──────┘      product_reviews  ◄── product_id, customer_id, order_id
                            │ product_id         │ order_id    support_tickets  ◄── customer_id, order_id
 ┌────────────┐      ┌──────┴───────┐            │             browsing_sessions◄── customer_id, order_id
 │ customers  │◄─────│    orders    │◄───────────┘
 └────────────┘      └──────┬───────┘
                            │ order_id
              ┌─────────────┼─────────────┐
         ┌────┴────┐  ┌─────┴────┐  ┌─────┴───┐
         │payments │  │shipments │  │ returns │
         └─────────┘  └──────────┘  └─────────┘
```

Les deux bases partagent **trois identifiants**, au même format des deux côtés. C'est ce qui rend possibles les
questions hybrides :

| Identifiant | Format | SQLite | MongoDB |
|---|---|---|---|
| `customer_id` | `CUS-000123` | `customers` | `support_tickets`, `product_reviews`, `browsing_sessions` |
| `product_id` | `PRD-00042` | `products` | `product_catalog`, `product_reviews` |
| `order_id` | `ORD-0001234` | `orders` | `support_tickets`, `product_reviews`, `browsing_sessions` |

Ces huit correspondances sont décrites dans [correspondances.json](correspondances.json) (voir la section 4).

---

## 2. Les tables SQL (`ecommerce.db`, ou réparties sur PostgreSQL, MySQL et SQLite)

| Table | Lignes | Rôle | Colonnes principales |
|---|---|---|---|
| `customers` | 12 000 | Clients | `customer_id`, `first_name`, `last_name`, `email`, `gender`, `birth_date`, `city`, `postal_code`, `region`, `signup_date`, `acquisition_channel`, `loyalty_tier` (bronze, argent, or, platine), `newsletter_optin` |
| `categories` | 20 | Catégories de produits | `category_id`, `name`, `parent_category` (High-Tech, Maison, Mode…) |
| `products` | 1 500 | Catalogue (prix, stock) | `product_id`, `sku`, `name`, `category_id`, `brand`, `unit_price` (TTC), `cost_price` (achat HT), `stock_quantity`, `weight_kg`, `launch_date`, `is_active` |
| `orders` | 42 000 | Commandes | `order_id`, `customer_id`, `order_date`, `status` (livree, expediee, en_preparation, annulee, retournee), `sales_channel` (site_web, app_ios, app_android), `promo_code`, `subtotal`, `discount_amount`, `shipping_fee`, `total_amount` |
| `order_items` | 78 000 | Lignes de commande | `order_item_id`, `order_id`, `product_id`, `quantity`, `unit_price`, `line_total` |
| `payments` | 42 000 | Paiements | `payment_id`, `order_id`, `payment_method` (carte_bancaire, paypal, apple_pay, virement, paiement_3x), `amount`, `status` (accepte, refuse, rembourse), `paid_at` |
| `shipments` | 40 200 | Livraisons | `shipment_id`, `order_id`, `carrier`, `warehouse`, `shipped_date`, `promised_date`, `delivered_date`, `delivery_status` (livre_a_temps, livre_en_retard, en_transit, perdu), `delay_days` |
| `returns` | 3 265 | Retours produits | `return_id`, `order_id`, `product_id`, `return_date`, `reason` (produit_endommage, defectueux, non_conforme, changement_avis, taille_inadaptee), `refund_amount`, `status` |

Dates au format `AAAA-MM-JJ HH:MM:SS`, montants en euros.

---

## 3. MongoDB — base `ecommerce`

### `product_reviews` (22 045 avis)
Avis laissés après livraison. Le texte est libre, certains champs sont optionnels (`photos`, `merchant_reply`).
```json
{ "review_id": "REV-0000412", "product_id": "PRD-00317", "customer_id": "CUS-004821", "order_id": "ORD-0002210",
  "rating": 2, "title": "Décevant",
  "comment": "La qualité est moyenne, je m'attendais à mieux. Colis arrivé avec 4 jours de retard.",
  "verified_purchase": true, "helpful_votes": 3, "tags": ["livraison_lente"],
  "created_at": "2023-06-02T18:11:40Z",
  "merchant_reply": { "text": "Nous sommes désolés…", "replied_at": "2023-06-03T09:00:00Z" } }
```

### `support_tickets` (6 589 tickets SAV)
Une demande au service client, avec la **conversation complète** dans le tableau imbriqué `messages`.
`category` : retard_livraison, produit_endommage, produit_non_conforme, remboursement, paiement, compte, question_produit.
```json
{ "ticket_id": "TCK-000064", "customer_id": "CUS-002232", "order_id": "ORD-0000374",
  "category": "produit_endommage", "channel": "email", "priority": "haute", "status": "resolu",
  "created_at": "2023-02-09T10:49:33Z", "closed_at": "2023-02-10T23:19:31Z", "first_response_minutes": 660,
  "messages": [ { "from": "client", "sent_at": "…", "text": "…l'article est endommagé (photos jointes)." },
                { "from": "agent", "author": "Karim (SAV)", "sent_at": "…", "text": "Toutes nos excuses…" } ],
  "satisfaction_score": 3, "attachments": [ { "type": "photo", "url": "…" } ] }
```

### `browsing_sessions` (28 124 sessions)
Parcours de clients connectés sur le site et l'application. `events` liste les actions dans l'ordre (search,
view_product, add_to_cart, checkout).
```json
{ "session_id": "SES-0000057", "customer_id": "CUS-000912", "started_at": "2023-01-04T20:02:13Z",
  "duration_seconds": 412, "device": { "type": "mobile", "os": "iOS", "browser": "App" },
  "traffic_source": "instagram", "utm_campaign": "soldes_hiver",
  "events": [ { "type": "search", "query": "casque bluetooth", "at": "…" },
              { "type": "view_product", "product_id": "PRD-00087", "at": "…" },
              { "type": "add_to_cart", "product_id": "PRD-00087", "at": "…" } ],
  "converted": false, "cart_abandoned": true }
```

### `product_catalog` (1 500 fiches)
Fiche marketing de chaque produit. Le **schéma de `attributes` change selon la catégorie** : `ram_go` et `stockage_go`
pour un smartphone, `matiere` et `coupe` pour un vêtement, `classe_energie` pour l'électroménager, `auteur` et `pages`
pour un livre… `variants` (couleur, taille, stock) n'existe que pour certains produits.

Dates au format ISO `AAAA-MM-JJTHH:MM:SSZ`, stockées en chaînes de caractères.

---

## 4. Charger la base dans DataTalk

### Avec Docker (recommandé) : tout est automatique
Depuis `datatalk/` : `docker compose up -d`. Au **premier démarrage** :
1. PostgreSQL, MySQL et MongoDB chargent leurs données (environ une minute) ;
2. le backend enregistre les 4 sources de [sources_demo.json](sources_demo.json), les analyse, et installe les
   correspondances confirmées de [correspondances_demo.json](correspondances_demo.json).

Il reste seulement à importer les **règles métier** dans l'interface (http://localhost:5173) :
[regles_metier.txt](regles_metier.txt) (définitions du CA, d'un client actif, d'un retard…).

Pour tout recharger depuis zéro : `docker compose down -v`, supprimer `data/sources.json`, `data/sources/` et
`data/mappings.json`, puis `docker compose up -d`.

### Sans Docker
Ajouter les sources dans l'interface, section **« Sources de données »** :
- *SQLite (fichier)* : `sqlite/logistique.db`, ou `sqlite/ecommerce.db` pour avoir les 8 tables dans une seule base ;
- *MongoDB (export JSON)* : `mongodb/ecommerce.json` (moteur embarqué, sans serveur) ;
- PostgreSQL et MySQL : charger `postgres/init.sql` et `mysql/init.sql` dans vos serveurs, puis les ajouter par leur URL.

Ajouter ensuite les correspondances dans la section **« Correspondances entre bases »** : confirmer les propositions
justes, ou en ajouter à la main.

### Régénérer les données
```bash
python dataset_ecommerce/generate.py         # ≈ 40 s, bibliothèque standard uniquement
python dataset_ecommerce/split_sources.py    # répartition sur PostgreSQL, MySQL et SQLite
```
Pour changer la taille, modifier `N_CUSTOMERS`, `N_ORDERS` et `N_PRODUCTS` en haut du script.

---

## 5. Tendances volontairement cachées dans les données

Les données ne sont pas purement aléatoires : des causes et des effets y sont inscrits, que les questions doivent
permettre de retrouver.

| Tendance | Où la voir |
|---|---|
| **Le transporteur « Relais Express » est en retard une fois sur trois** (≈ 32 %, contre 6 % pour Chronopost) | `shipments` |
| Les retards entraînent des **tickets `retard_livraison`** et des **avis moins bien notés** (2,95 en moyenne contre 3,75) | hybride : `shipments` → `support_tickets`, `product_reviews` |
| Les produits **fragiles** (high-tech, vaisselle, électroménager…) arrivent plus souvent cassés : retours `produit_endommage` et tickets associés | `returns`, `support_tickets` |
| Les commandes de **colis lourds** (gros électroménager, meubles) et celles de **décembre** sont plus souvent en retard | `shipments`, `products` |
| **Saisonnalité** : pic au Black Friday (22-30 novembre, code `BLACKFRIDAY`) et en décembre | `orders` |
| **Croissance** : le nombre de commandes double chaque année (2023 → 2025) | `orders` |
| Les clients **or et platine** commandent beaucoup plus (7 et 12,4 commandes en moyenne, contre 1,7 pour bronze) | `customers`, `orders` |
| Environ 4 % des produits sont de **qualité médiocre** : mauvaises notes, retours `defectueux` et `non_conforme` | `product_reviews`, `returns` |
| Les articles de **mode** sont souvent retournés pour `taille_inadaptee` | `returns`, `categories` |

---

## 6. Questions d'exemple et réponses attendues

Les réponses ci-dessous ont été calculées directement sur les fichiers, sans passer par DataTalk. Elles servent de
**référence pour évaluer** les réponses du système.

Les questions ci-dessous valent pour toutes les configurations. La colonne **Bases** indique celles qu'elles
touchent dans la démo répartie sur 4 bases (PG = PostgreSQL ventes, My = MySQL catalogue, SQ = SQLite logistique,
Mo = MongoDB relation client).

**Une seule base**

| Question | Bases | Réponse attendue |
|---|---|---|
| Combien de clients par ville ? (top 5) | PG | Paris 2 417, Lyon 998, Marseille 958, Toulouse 690, Bordeaux 584 |
| Quel est le chiffre d'affaires 2025 ? | PG | 9 147 591,27 € (commandes non annulées) |
| Quel est le panier moyen ? | PG | 386,80 € |
| Quel transporteur a le plus de livraisons en retard ? | SQ | Relais Express (32,2 %), puis Mondial Relay (15,5 %) |
| Quels sont les motifs de contact les plus fréquents au SAV ? | Mo | retard_livraison 2 687, produit_endommage 1 150, question_produit 609 |
| Quelle est la note moyenne des avis ? | Mo | 3,75 / 5 |
| Quel est le taux de conversion des sessions ? Combien de paniers abandonnés ? | Mo | 7,6 % ; 12 589 paniers abandonnés |
| Quels tickets concernent un retard de livraison ? | Mo | 2 687 tickets (`category = "retard_livraison"`) |

**Deux bases**

| Question | Bases | Réponse attendue |
|---|---|---|
| Quelles villes comptent le plus de clients ayant signalé un produit endommagé ? | Mo → PG | Paris 190, Lyon 75, Marseille 74, Toulouse 72, Nantes 58 (1 031 clients) |
| Quel chiffre d'affaires représentent les clients qui ont ouvert un ticket pour retard de livraison ? | Mo → PG | 6 022 879,51 € (2 187 clients) |
| Combien de tickets SAV par niveau de fidélité ? | Mo → PG | argent 1 948, bronze 1 807, or 1 743, platine 1 091 |
| Quel chiffre d'affaires ont fait les produits de la marque Maison Nova ? | My → PG | 1 280 140,97 € (127 produits, commandes non annulées) |
| Quelles catégories rapportent le plus ? | PG → My | Ordinateurs portables (≈ 3,32 M€), Smartphones (≈ 2,85 M€), Télévisions (≈ 1,47 M€) ¹ |
| Quelle est la note moyenne des avis selon le transporteur de la commande ? | SQ ↔ Mo | Relais Express 3,59, Mondial Relay 3,72, Colissimo 3,76, DPD 3,81, Chronopost 3,87 ¹ |
| Quelles marques ont le plus de produits mal notés (moyenne < 3, au moins 10 avis) ? | Mo → My | Maison Nova 7, Jules&Co 6, Bioderma-B 5 (93 produits en tout) |

**Trois et quatre bases**

| Question | Bases | Réponse attendue |
|---|---|---|
| Combien de produits par catégorie ont été retournés pour casse par des clients parisiens ? | PG → SQ → My | Décoration 31, Petit électroménager 25, Smartphones 24, Beauté 24, Vaisselle 21 (155 produits ; 8 247 commandes parisiennes transmises) |
| Par quels transporteurs ont été livrées les commandes des clients ayant laissé un avis à 1 étoile ? | Mo → PG → SQ | Colissimo 2 458, Mondial Relay 1 560, Relais Express 1 129, DPD 1 084, Chronopost 960 (909 clients, 7 462 commandes) |
| Parmi les clients ayant signalé un retard de livraison, combien de produits par catégorie ont-ils retournés ? | Mo → PG → SQ → My | Beauté 60, Smartphones 52, Décoration 51, Petit électroménager 50, Mode homme 44 (592 produits ; 2 187 clients, 16 134 commandes) |

¹ Ces deux questions **combinent des mesures de deux bases** (un chiffre d'affaires de PostgreSQL regroupé par une
catégorie de MySQL, une note de MongoDB regroupée par un transporteur de SQLite). La chaîne d'étapes de DataTalk filtre
d'une base à l'autre, puis agrège dans la dernière : elle ne couvre ce cas que si la jointure en mémoire des deux
dernières étapes suffit. Ce sont de bons cas pour discuter les **limites** du système dans le mémoire.

---

## 7. Limites

- Les données sont **synthétiques**. Elles sont réalistes dans leur structure et leurs ordres de grandeur, mais ce ne
  sont pas de vraies données d'entreprise. Il faut le préciser dans le mémoire.
- Les textes (avis, messages SAV) viennent de modèles de phrases : ils sont moins variés que de vrais textes de clients.
- Les dates MongoDB sont des chaînes ISO, pas des `Date` BSON. Elles se comparent correctement en ordre
  alphabétique (`"$gte": "2025-01-01"`).
