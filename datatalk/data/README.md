# DataTalk — espace de travail (`data/`)

Tout ce dossier est **généré par l'application** et reste local (il peut contenir des mots de passe) :

| Fichier | Contenu |
|---|---|
| `sources.json` | Sources de données enregistrées : `{id, name, kind, config}` (kind : sqlite, postgres, mysql, mongodb). Les URL peuvent contenir un mot de passe : ce fichier n'est jamais publié ni renvoyé à l'interface. |
| `sources/<id>/docs.json` | Documentation du schéma de la source (tables/colonnes typées ou collections/champs, valeurs d'exemple, valeurs exactes des colonnes catégorielles, nombre de lignes). |
| `sources/<id>/data.db`, `data.json` | Base SQLite ou export MongoDB importés depuis l'interface. |
| `mappings.json` | Correspondances entre deux sources : `{entity, left: {source, container, key}, right: {...}, status, source}`. Seules les correspondances `confirmed` (ou ajoutées à la main) servent à relier deux bases. |
| `business_rules.json` | Règles métier importées (RAG). |
| `llm_settings.json` | Modèle principal choisi dans l'interface (Claude ou Ollama). |

Exemple de correspondance :

```json
{
  "entity": "customer",
  "left":  {"source": "ventes_pg", "container": "customers", "key": "customer_id"},
  "right": {"source": "ecommerce_mongo", "container": "support_tickets", "key": "customer_id"},
  "status": "confirmed",
  "source": "manual"
}
```

L'ancien format (une SQLite dans `sqlite/data.db` + un MongoDB dans `mongodb/`) est converti
automatiquement en sources au premier démarrage.
