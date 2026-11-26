# DataTalk — interroger SQLite, PostgreSQL, MySQL et MongoDB en langage naturel

## Objectif

DataTalk est une plateforme de *Business Intelligence conversationnelle* : l'utilisateur pose une question en français,
sans connaître SQL ni MongoDB, et obtient **une réponse rédigée en langage naturel**. On peut brancher **autant de bases
que nécessaire**, de quatre types : SQLite, PostgreSQL, MySQL et MongoDB. Une question peut porter sur une seule base
ou sur plusieurs à la fois (jusqu'à 4). Les requêtes utilisées sont toujours affichées pour que le résultat reste
vérifiable, et les bases ne sont jamais modifiées.

## Méthode

Un pipeline d'agents (LangGraph) traite chaque question :

```
question ─► routeur ─┬─ 1 base ─────────────────────────► agent de requête ─┐
                     └─ plusieurs bases ─► planificateur ─► étape 1 ─► … ─► étape N ┴─► rédaction de la réponse
                                                                                       (en français)
```

- **Routeur** : à partir du catalogue de toutes les bases (moteur, tables ou collections, colonnes), décide quelle(s)
  base(s) interroger.
- **Agent de requête** (un par étape) : un LLM écrit la requête dans le **dialecte de la base** (SQLite, PostgreSQL,
  MySQL ou pipeline MongoDB), à partir du schéma (types et valeurs exactes des colonnes) et des règles métier retrouvées
  par un **RAG** (embeddings). La requête est **validée avant d'être exécutée**, puis corrigée automatiquement en cas de
  rejet (3 tentatives) :
  - lecture seule uniquement (aucun `INSERT`, `DELETE`, `CREATE`, `$out`, `$merge`…), contrôlée par le code, puis par
    la base elle-même (fichier SQLite en lecture seule, transaction `READ ONLY` pour PostgreSQL et MySQL) ;
  - requête compilée par la base (`EXPLAIN`) : tables et colonnes inventées, syntaxe du dialecte ; champs MongoDB vérifiés ;
  - vérification sémantique par un LLM : la requête répond-elle à la question ?
- **Question sur plusieurs bases** : le planificateur la **découpe en une chaîne de 2 à 4 sous-questions dépendantes**,
  une par base. Chaque étape applique ses conditions et transmet les identifiants des entités retenues à l'étape
  suivante ; le code les injecte dans la requête suivante (le LLM ne les recopie jamais) ; la dernière étape répond.
  Deux bases sont reliées par une **correspondance** (ex. `ventes.customers.customer_id ↔
  relation_client.support_tickets.customer_id`). Les correspondances sont **proposées automatiquement** (ressemblance
  des noms, valeurs retrouvées dans l'autre base) mais **ne servent qu'une fois confirmées** dans l'interface : une
  jointure fausse donnerait une réponse fausse sans message d'erreur.
- **Modèles** : au choix dans l'interface, **Claude** (API) ou un **modèle open source local servi par Ollama**
  (ex. Qwen2.5-14B). En option, des modèles open source spécialisés écrivent les requêtes (SQLCoder pour le SQL,
  Qwen2.5-Coder pour MongoDB), hébergés sur Google Colab (étape 7).

**Limite de la chaîne d'étapes** : chaque étape *filtre* et transmet des identifiants ; seule la dernière *agrège*.
Une question qui combine des **mesures** venant de deux bases (ex. un chiffre d'affaires de PostgreSQL par catégorie de
MySQL) n'est couverte que si la jointure en mémoire des deux dernières étapes suffit.

## Utilisation

### 1. Prérequis
Python 3.10 ou plus récent, Node.js, une clé API Claude. MongoDB n'est nécessaire que pour se connecter à une base
MongoDB existante (un export JSON peut aussi être importé sans serveur).

### 2. Installation
```bash
git clone https://github.com/Emmanuella-05/memoire_2026.git
cd memoire_2026/datatalk
git checkout second

python -m venv venv
source venv/Scripts/activate        # Windows (Git Bash) ; Linux/macOS : source venv/bin/activate
pip install -r requirements.txt
```

### 3. Configuration
```bash
cp .env.example .env
```
Ouvrir `.env` et renseigner au minimum `CLAUDE_API_KEY`. Ne jamais commiter ce fichier.

### 4. Lancer le projet

**Avec Docker (recommandé)**, depuis `datatalk/` :
```bash
docker compose up -d --build        # interface : http://localhost:5173 · API : http://localhost:8000/docs
```
Au premier démarrage, la **démo Maison Nova répartie sur 4 bases** (PostgreSQL, MySQL, SQLite, MongoDB) est chargée
et enregistrée automatiquement, avec ses correspondances confirmées : voir `datatalk/dataset_ecommerce/README.md`.

**Sans Docker**, deux terminaux ouverts dans `datatalk/` :
```bash
# Terminal 1 — backend (environnement virtuel activé)
python -m uvicorn backend.main:app --reload       # http://localhost:8000/docs

# Terminal 2 — interface
cd frontend
npm install
npm run dev                                       # http://localhost:5173
```
Au premier lancement, un petit modèle d'embeddings (≈ 90 Mo) est téléchargé : attendre `Application startup complete`.

### 5. Ajouter des sources de données
Dans l'interface, section **« Sources de données »**, bouton **Ajouter une source** :
- **PostgreSQL** ou **MySQL** : une URL de connexion, par exemple `postgresql://lecteur:motdepasse@hôte:5432/base` ou
  `mysql://lecteur:motdepasse@hôte:3306/base`. Utiliser de préférence un compte qui n'a que le droit `SELECT`.
- **MongoDB** : l'URI (`mongodb://hôte:27017`) et le nom de la base ; ou un **export JSON** `{ "collection": [ {...} ] }`
  (sans serveur).
- **SQLite** : un fichier `.db`.

Chaque source est testée, puis son schéma est documenté automatiquement. Ensuite :
1. **Règles métier** (facultatif) : un fichier de règles, par exemple la définition d'un « client actif ».
2. **Correspondances entre bases** : vérifier les propositions et **confirmer** celles qui sont justes (ou en ajouter à
   la main). Seules les correspondances confirmées servent à relier deux bases.

Les connexions sont enregistrées dans `data/sources.json` (local, ignoré par git, jamais renvoyé à l'interface).

### 6. Poser une question
Saisir une question en français, par exemple (démo Maison Nova) :
- une base : *« Combien de clients par ville ? »* (PostgreSQL)
- deux bases : *« Quelles villes comptent le plus de clients ayant signalé un produit endommagé ? »* (MongoDB → PostgreSQL)
- trois bases : *« Combien de produits par catégorie ont été retournés pour casse par des clients parisiens ? »*
  (PostgreSQL → SQLite → MySQL)

La réponse s'affiche en langage naturel. Le bloc **Traçabilité** montre le modèle utilisé, les bases choisies, et pour
chaque étape : la sous-question, la requête exécutée, le nombre d'identifiants transmis et le nombre de tentatives.

### 7. (Facultatif) Modèles open source sur Google Colab

Par défaut, Claude écrit les requêtes. Pour que **SQLCoder-7B** (SQL) et **Qwen2.5-Coder-7B** (MongoDB) les écrivent
à sa place, il faut les faire tourner sur un GPU : un PC de 8 Go de RAM sans GPU ne les supporte pas. Le projet reste
sur le PC et appelle les modèles à distance. Claude garde la classification, le plan hybride, les validations et la
réponse finale.

**Les trois clés à ne pas confondre**

| Nom | D'où elle vient | Où la mettre |
|---|---|---|
| `NGROK_AUTHTOKEN` | ton compte gratuit sur ngrok.com (*Your Authtoken*) | Colab uniquement |
| `LLM_API_KEY` | **tu l'inventes** : une suite longue et aléatoire, qui protège l'URL publique | Colab **et** `.env` du PC (même valeur) |
| `CLAUDE_API_KEY` | console.anthropic.com | `.env` du PC uniquement |

Pour générer `LLM_API_KEY` : `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

**Sur Colab (à refaire à chaque session)**
1. Ouvrir un nouveau notebook sur colab.research.google.com, puis *Exécution → Modifier le type d'exécution → GPU T4*.
2. Dans le panneau **Fichiers** (icône dossier, à gauche), importer `datatalk/colab/llm_server.py` depuis ce dépôt.
   Vérifier avec une cellule `!ls /content` que le fichier est bien là.
3. Exécuter ces trois cellules, l'une après l'autre :
```python
# Cellule 1 : dépendances
!pip install -q fastapi uvicorn pyngrok accelerate bitsandbytes
```
```python
# Cellule 2 : clés
import os
os.environ["NGROK_AUTHTOKEN"] = "TON_JETON_NGROK"
os.environ["LLM_API_KEY"] = "TA_CLE_INVENTEE"
```
```python
# Cellule 3 : démarrage (reste « en cours » : c'est normal, ne pas l'arrêter)
!python /content/llm_server.py
```
4. Attendre : le premier démarrage télécharge les modèles (plusieurs minutes). Le serveur affiche
   `URL publique : https://xxxx.ngrok-free.app`, puis `sqlcoder-7b-2 prêt` et `qwen2.5-coder-7b prêt`. Ne pas poser de
   question avant ces deux lignes.

**Sur le PC**
1. Dans `datatalk/.env`, renseigner (sans guillemets) :
```
LLM_BASE_URL=https://xxxx.ngrok-free.app
LLM_API_KEY=TA_CLE_INVENTEE
```
2. Redémarrer le backend (Ctrl+C, puis relancer la commande de l'étape 4).
3. Vérifier la connexion : ouvrir `http://localhost:8000/docs`, lancer `POST /llm/test`, on attend `"ok": true`.
4. Poser une question : la ligne d'état de l'interface indique « requêtes générées par des modèles ouverts », et
   « Traçabilité » montre la question traduite en anglais pour les modèles.

**À savoir**
- L'URL ngrok gratuite **change à chaque session** : mettre à jour `LLM_BASE_URL` dans `.env` et redémarrer le backend.
- Colab gratuit coupe la session après un temps d'inactivité : relancer les cellules 2 et 3.
- Chaque question fait plusieurs appels de modèles : compter quelques secondes à quelques dizaines de secondes.
- Revenir à Claude sans rien supprimer : `DATATALK_GENERATOR=claude` dans `.env` (ou vider `LLM_BASE_URL`), puis
  redémarrer le backend. `DATATALK_FIX_WITH=claude` fait corriger les requêtes ratées par Claude plutôt que par
  le modèle ouvert.

**En cas de problème**
- *« No such file or directory : llm_server.py »* : le fichier n'est pas importé dans Colab (étape 2).
- *Erreur ngrok « invalid endpoint configuration »* : exécuter `!pip install -q -U pyngrok`, puis relancer la cellule 3.
- *« Le serveur de modèles ouverts refuse la clé »* : `LLM_API_KEY` diffère entre Colab et `.env`.
- *« HTTP 500 »* : la cause est écrite dans le message ; la trace complète s'affiche dans la cellule 3 de Colab
  (souvent une mémoire GPU saturée : le serveur réessaie seul avec moins de faisceaux).
- *« Prompt trop long »* : le schéma ou les règles métier sont trop volumineux pour le GPU.

## Remarques

- Les bases ne sont **jamais modifiées** : toute requête d'écriture est refusée (par le code, puis par la base).
- Un extrait des résultats est envoyé à l'API Claude pour rédiger la réponse : ne pas utiliser de données confidentielles
  sans l'accord de leur propriétaire.
- Les fichiers `data/` générés par l'application (sources et leurs mots de passe, documentation, correspondances,
  imports) et le fichier `.env` sont locaux et ne doivent pas être publiés.