#!/bin/bash
# Charge les bases DAB compatibles avec DataTalk dans les conteneurs (à lancer depuis datatalk/).
#   PostgreSQL : bookreview_db, googlelocal_db (exports pg_dump vérifiés : CREATE TABLE + COPY, rien d'autre)
#   MongoDB    : articles_db (agnews), civic_db (civic_unstructured), domain_docs_db (krama) via mongorestore
#   SQLite     : lues sur place par DataTalk (/app/research/..., en lecture seule)
# L'utilisateur datatalk_ro reçoit seulement le droit de lecture (SELECT).
set -euo pipefail
DAB=/research/DataAgentBench

for pair in "bookreview_db:query_bookreview/query_dataset/books_info.sql" \
            "googlelocal_db:query_googlelocal/query_dataset/business_description.sql"; do
  db=${pair%%:*}; file=${pair#*:}
  echo "== PostgreSQL $db"
  docker compose exec -T postgres psql -q -U admin -d ventes -c "DROP DATABASE IF EXISTS $db" -c "CREATE DATABASE $db"
  # Les lignes « SET transaction_timeout » (PostgreSQL 17) et « OWNER TO postgres » échouent sans conséquence.
  docker compose exec -T postgres psql -q -U admin -d "$db" -f "$DAB/$file" 2>&1 | grep -vE "transaction_timeout|role \"postgres\" does not exist" || true
  docker compose exec -T postgres psql -q -U admin -d "$db" \
    -c "GRANT CONNECT ON DATABASE $db TO datatalk_ro" -c "GRANT USAGE ON SCHEMA public TO datatalk_ro" \
    -c "GRANT SELECT ON ALL TABLES IN SCHEMA public TO datatalk_ro"
  docker compose exec -T postgres psql -U admin -d "$db" -tAc \
    "SELECT relname || ' : ' || n_live_tup || ' lignes' FROM pg_stat_user_tables"
done

for folder in query_agnews/query_dataset/agnews_articles query_civic_unstructured/query_dataset/civic_docs_dump \
              query_krama/query_dataset/domain_docs; do
  echo "== MongoDB $folder"
  docker compose exec -T mongo mongorestore --quiet --drop "$DAB/$folder"
done
docker compose exec -T mongo mongosh --quiet --eval '
  for (const d of ["articles_db", "civic_db", "domain_docs_db"]) {
    const x = db.getSiblingDB(d);
    print(d, JSON.stringify(Object.fromEntries(x.getCollectionNames().map(c => [c, x[c].countDocuments()]))));
  }'
