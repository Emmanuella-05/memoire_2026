"""Adaptateurs : une interface commune pour SQLite, PostgreSQL, MySQL et MongoDB.

Chaque adaptateur sait :
  - tester la connexion et documenter le schéma (analyze) : tables/colonnes typées,
    valeurs d'exemple, valeurs exactes des colonnes catégorielles, nombre de lignes ;
  - fournir des valeurs de clés et compter des correspondances (détection des liens entre bases) ;
  - contrôler une requête (lecture seule, puis compilation sans exécution) ;
  - l'exécuter en lecture seule, avec délai maximal et plafond de lignes ;
  - (SQL) écrire la CTE selected_ids(id) dans son dialecte.

Lecture seule, défense en profondeur :
  1. contrôle textuel commun (tools/sql_tools.sql_rejection_reason, tools/mongo_tools.pipeline_rejection_reason) ;
  2. SQLite : fichier ouvert en mode ro + authorizer ; PostgreSQL : default_transaction_read_only ;
     MySQL : SET SESSION TRANSACTION READ ONLY ; MongoDB : pipeline d'agrégation seulement ;
  3. recommandé : un utilisateur de base qui n'a que le droit SELECT (la démo en crée un).
"""

from __future__ import annotations

import datetime as _dt
import decimal
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from ..tools.catalog_tools import DataSourceUnavailable
from ..tools.mongo_tools import (
    MAX_FETCH_ROWS,
    _aggregate,
    analyze_mongo_payload,
    check_mongo_connection,
    collection_rejection_reason,
    drop_cached_engine,
    execute_mongo,
    pipeline_rejection_reason,
    read_live_mongodb,
    read_payload_file,
)
from ..tools.naming import TEXT_TYPES, key_like, short
from ..tools.sql_tools import (
    QUERY_TIMEOUT_S,
    analyze_sqlite_schema,
    execute_sql,
    open_readonly,
    sql_compile_error,
    sql_rejection_reason,
)
from .registry import Source

SAMPLE_VALUES_PER_COLUMN = 3
MAX_ENUM_VALUES = 20          # au plus 20 valeurs distinctes pour qu'une colonne soit « catégorielle »
MONGO_SAMPLE_DOCS = 2000


def clean_value(value: Any) -> Any:
    """Valeur renvoyée par un pilote -> valeur JSON simple (Decimal, dates, UUID, octets)."""
    if isinstance(value, decimal.Decimal):
        return int(value) if value.as_tuple().exponent >= 0 else float(value)   # NUMERIC(10,2) -> float
    if isinstance(value, _dt.datetime):
        return value.isoformat(sep=" ")
    if isinstance(value, (_dt.date, _dt.time)):
        return value.isoformat()
    if isinstance(value, _dt.timedelta):
        return str(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


# ---------------------------------------------------------------------------
# SQL (trois dialectes)
# ---------------------------------------------------------------------------

DIALECT_RULES = {
    "sqlite": (
        "Dialecte SQLite : les dates sont du TEXTE au format 'AAAA-MM-JJ HH:MM:SS' ; utilise strftime('%Y', col), "
        "date(col), julianday() ; pas de ILIKE, pas de DATE_TRUNC, pas de cast ::type ; LIKE est insensible à la casse.",
        "The database is SQLite (not PostgreSQL): no ILIKE, no DATE_TRUNC, no :: casts; dates are TEXT "
        "'YYYY-MM-DD HH:MM:SS', use strftime() and date(); use LIKE for text search",
    ),
    "postgresql": (
        "Dialecte PostgreSQL : utilise DATE_TRUNC, EXTRACT(YEAR FROM col), col::date, ILIKE pour une recherche "
        "insensible à la casse ; ROUND(x::numeric, 2) ; guillemets doubles pour un identifiant inhabituel.",
        "The database is PostgreSQL: use DATE_TRUNC, EXTRACT(YEAR FROM col), col::date, ILIKE for "
        "case-insensitive search, ROUND(x::numeric, 2)",
    ),
    "mysql": (
        "Dialecte MySQL 8 : utilise YEAR(col), MONTH(col), DATE(col), DATE_FORMAT(col, '%Y-%m') ; pas de ILIKE "
        "(LIKE est insensible à la casse), pas de cast ::type, pas de FULL OUTER JOIN ; accents graves `col` "
        "pour un identifiant inhabituel.",
        "The database is MySQL 8: use YEAR(col), MONTH(col), DATE(col), DATE_FORMAT(col, '%Y-%m'); no ILIKE "
        "(LIKE is case-insensitive), no :: casts, no FULL OUTER JOIN",
    ),
}
DIALECT_NAMES = {"sqlite": "SQLite", "postgresql": "PostgreSQL", "mysql": "MySQL"}


def _sql_literal(value: Any, dialect: str) -> str:
    if isinstance(value, bool):
        return ("TRUE" if value else "FALSE") if dialect == "postgresql" else ("1" if value else "0")
    if isinstance(value, (int, float)):
        return repr(value)
    text = str(value)
    if dialect == "mysql":
        text = text.replace("\\", "\\\\")
    return "'" + text.replace("'", "''") + "'"


class SQLAdapter:
    family = "sql"
    dialect = "sqlite"
    paramstyle = "?"

    def __init__(self, source: Source):
        self.source = source

    # --- à fournir par chaque moteur -------------------------------------------------------------
    def _rows(self, query: str, params: list[Any] | None = None,
              max_rows: int = MAX_FETCH_ROWS) -> list[dict[str, Any]]:
        raise NotImplementedError

    def _introspect(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def compile_error(self, query: str) -> str | None:
        raise NotImplementedError

    # --- commun -----------------------------------------------------------------------------------
    @property
    def dialect_name(self) -> str:
        return DIALECT_NAMES[self.dialect]

    def dialect_rules(self, lang: str = "fr") -> str:
        return DIALECT_RULES[self.dialect][0 if lang == "fr" else 1]

    def quote(self, name: str) -> str:
        if self.dialect == "mysql":
            return "`" + name.replace("`", "``") + "`"
        return '"' + name.replace('"', '""') + '"'

    def test(self) -> None:
        self._rows("SELECT 1")

    def check(self, query: str) -> str | None:
        """Raison du rejet (lecture seule, puis compilation par la base), ou None."""
        return sql_rejection_reason(query) or self.compile_error(query)

    def execute(self, query: str, max_rows: int | None = None) -> list[dict[str, Any]]:
        reason = sql_rejection_reason(query)
        if reason:
            raise ValueError(reason)
        return self._rows(query, max_rows=max_rows or MAX_FETCH_ROWS)

    def _distinct_values(self, table: str, column: dict[str, Any]) -> list[Any]:
        """Toutes les valeurs d'une colonne texte catégorielle (peu de valeurs, qui se répètent), sinon []."""
        declared = str(column.get("type") or "").upper()
        if declared and not any(t in declared for t in TEXT_TYPES):
            return []
        name = column["name"]
        if column.get("primary_key") or key_like(name):
            return []
        q, t = self.quote(name), self.quote(table)
        try:
            rows = self._rows(f"SELECT {q} AS v, COUNT(*) AS n FROM {t} WHERE {q} IS NOT NULL "
                              f"GROUP BY {q} ORDER BY n DESC LIMIT {MAX_ENUM_VALUES + 1}")
        except Exception:
            return []
        if not rows or len(rows) > MAX_ENUM_VALUES:
            return []
        rows = sorted(rows, key=lambda r: (-int(r["n"]), str(r["v"])))   # ordre stable, quel que soit le moteur
        values = [r["v"] for r in rows]
        total = sum(int(r["n"]) for r in rows)
        if not all(isinstance(v, str) and len(v) <= 40 for v in values) or total < 2 * len(values):
            return []   # valeurs presque toutes différentes : identifiants / texte libre, pas une catégorie
        return values

    def analyze(self) -> dict[str, Any]:
        """Schéma documenté : tables, colonnes typées, clés, nombre de lignes, valeurs d'exemple/exactes."""
        tables = self._introspect()
        for table in tables:
            table.setdefault("description", "")
            t = self.quote(table["name"])
            try:
                table["row_count"] = int(self._rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"])
            except Exception:
                table["row_count"] = None
            for column in table["columns"]:
                if any(x in column["type"].upper() for x in ("BLOB", "BYTEA", "BINARY")):
                    continue
                q = self.quote(column["name"])
                try:
                    values = [short(r["v"]) for r in self._rows(
                        f"SELECT DISTINCT {q} AS v FROM {t} WHERE {q} IS NOT NULL LIMIT {SAMPLE_VALUES_PER_COLUMN}")]
                except Exception:
                    values = []
                if values:
                    column["sample_values"] = values
                enum = self._distinct_values(table["name"], column)
                if enum:
                    column["distinct_values"] = enum
        return {"database": self.source.kind, "dialect": self.dialect, "tables": tables}

    def key_values(self, table: str, column: str, limit: int) -> list[Any]:
        q, t = self.quote(column), self.quote(table)
        return [r["v"] for r in self._rows(f"SELECT DISTINCT {q} AS v FROM {t} WHERE {q} IS NOT NULL LIMIT {int(limit)}")]

    def count_matches(self, table: str, column: str, values: list[Any]) -> int:
        """Nombre de valeurs distinctes de `values` présentes dans TOUTE la colonne."""
        if not values:
            return 0
        q, t = self.quote(column), self.quote(table)
        marks = ", ".join([self.paramstyle] * len(values))
        params = [str(v) for v in values] if self._column_is_text(table, column) else list(values)
        rows = self._rows(f"SELECT COUNT(DISTINCT {q}) AS n FROM {t} WHERE {q} IN ({marks})", params)
        return int(rows[0]["n"]) if rows else 0

    def _column_is_text(self, table: str, column: str) -> bool:
        for t in self.source.docs().get("tables", []):
            if t.get("name") == table:
                for c in t.get("columns", []):
                    if c.get("name") == column:
                        return any(x in str(c.get("type", "")).upper() for x in TEXT_TYPES)
        return True

    def ids_cte(self, keys: list[Any]) -> str:
        """CTE selected_ids(id) contenant les identifiants transmis par l'étape précédente."""
        if not keys:
            # aucune ligne : CTE vide mais valide dans les trois dialectes
            return "selected_ids(id) AS (SELECT NULL AS id WHERE 1 = 0)"
        if self.dialect == "mysql":
            body = "VALUES " + ", ".join(f"ROW({_sql_literal(k, 'mysql')})" for k in keys)
        else:
            body = "VALUES " + ", ".join(f"({_sql_literal(k, self.dialect)})" for k in keys)
        return f"selected_ids(id) AS ({body})"


class SQLiteAdapter(SQLAdapter):
    dialect = "sqlite"
    paramstyle = "?"

    @property
    def path(self) -> Path:
        path = self.source.file_path("path")
        if path is None:
            raise DataSourceUnavailable(f"Source {self.source.id} : chemin du fichier SQLite manquant.")
        return path

    def _rows(self, query: str, params: list[Any] | None = None,
              max_rows: int = MAX_FETCH_ROWS) -> list[dict[str, Any]]:
        if params is None:
            return execute_sql(query, self.path, max_rows)      # lecture seule + délai maximal
        conn = open_readonly(self.path)
        try:
            return [dict(r) for r in conn.execute(query, params).fetchmany(max_rows)]
        finally:
            conn.close()

    def compile_error(self, query: str) -> str | None:
        return sql_compile_error(query, self.path)

    def _introspect(self) -> list[dict[str, Any]]:
        return analyze_sqlite_schema(self.path)["tables"]


# --- PostgreSQL / MySQL (SQLAlchemy) ---------------------------------------------------------------

_engines: dict[str, tuple[str, Any]] = {}
_engines_lock = threading.Lock()


def normalize_sql_url(kind: str, url: str) -> str:
    """postgres://… ou postgresql://… -> postgresql+psycopg://… ; mysql://… -> mysql+pymysql://…"""
    url = url.strip()
    if kind == "postgres":
        return re.sub(r"^postgres(?:ql)?(?:\+[a-z0-9]+)?://", "postgresql+psycopg://", url, flags=re.IGNORECASE)
    if kind == "mysql":
        return re.sub(r"^mysql(?:\+[a-z0-9]+)?://", "mysql+pymysql://", url, flags=re.IGNORECASE)
    return url


def _friendly_sql_error(exc: Exception) -> str:
    """Message lisible, sans jamais citer l'URL (mot de passe)."""
    text = str(getattr(exc, "orig", exc) or exc).strip().splitlines()[0][:300]
    return re.sub(r"[a-z][a-z0-9+]*://\S+", "<url>", text, flags=re.IGNORECASE)


class SQLAlchemyAdapter(SQLAdapter):
    paramstyle = "%s"

    def __init__(self, source: Source):
        super().__init__(source)
        self.dialect = "postgresql" if source.kind == "postgres" else "mysql"

    def _engine(self):
        try:
            from sqlalchemy import create_engine, event
        except ImportError as exc:  # pragma: no cover
            raise DataSourceUnavailable("Le paquet 'SQLAlchemy' n'est pas installé.") from exc
        url = normalize_sql_url(self.source.kind, self.source.config.get("url", ""))
        if not url:
            raise DataSourceUnavailable(f"Source {self.source.id} : URL de connexion manquante.")
        with _engines_lock:
            cached = _engines.get(self.source.id)
            if cached and cached[0] == url:
                return cached[1]
            timeout_ms = int(QUERY_TIMEOUT_S * 1000)
            if self.dialect == "postgresql":
                connect_args = {"connect_timeout": 5,
                                "options": f"-c default_transaction_read_only=on -c statement_timeout={timeout_ms}"}
            else:
                connect_args = {"connect_timeout": 5, "read_timeout": int(QUERY_TIMEOUT_S) + 5}
            try:
                engine = create_engine(url, pool_pre_ping=True, pool_size=3, max_overflow=2, connect_args=connect_args)
            except Exception as exc:
                raise ValueError(f"URL de connexion invalide : {_friendly_sql_error(exc)}") from exc
            if self.dialect == "mysql":
                @event.listens_for(engine, "connect")
                def _read_only(dbapi_conn, _record):   # chaque connexion MySQL : lecture seule + délai maximal
                    cur = dbapi_conn.cursor()
                    cur.execute("SET SESSION TRANSACTION READ ONLY")
                    cur.execute(f"SET SESSION max_execution_time = {timeout_ms}")
                    cur.close()
            _engines[self.source.id] = (url, engine)
            return engine

    def _raw(self):
        try:
            return self._engine().raw_connection()
        except (ValueError, DataSourceUnavailable):
            raise
        except Exception as exc:
            raise DataSourceUnavailable(f"{self.dialect_name} injoignable ({self.source.name}) : "
                                        f"{_friendly_sql_error(exc)}") from exc

    def _rows(self, query: str, params: list[Any] | None = None,
              max_rows: int = MAX_FETCH_ROWS) -> list[dict[str, Any]]:
        conn = self._raw()
        started = time.monotonic()
        try:
            cur = conn.cursor()
            try:
                if params is None:
                    cur.execute(query)          # sans paramètres : les « % » de la requête restent intacts
                else:
                    cur.execute(query, params)
                if cur.description is None:
                    return []
                columns = [d[0] for d in cur.description]
                rows = cur.fetchmany(max_rows + 1)
            except Exception as exc:
                elapsed = time.monotonic() - started
                if elapsed >= QUERY_TIMEOUT_S - 0.5 or "timeout" in str(exc).lower() or "max_execution_time" in str(exc):
                    raise TimeoutError(f"La requête dépasse {QUERY_TIMEOUT_S:.0f} s.") from exc
                raise ValueError(f"{self.dialect_name} : {_friendly_sql_error(exc)}") from exc
            finally:
                cur.close()
            if len(rows) > max_rows:
                raise ValueError(
                    f"Le résultat dépasse {max_rows} lignes : ajoutez un filtre, une agrégation ou un LIMIT.")
            return [{c: clean_value(v) for c, v in zip(columns, row)} for row in rows]
        finally:
            try:
                conn.rollback()
            except Exception:
                pass
            conn.close()

    def compile_error(self, query: str) -> str | None:
        try:
            self._rows(f"EXPLAIN {query}", max_rows=100_000)
            return None
        except DataSourceUnavailable:
            raise
        except Exception as exc:
            return f"{self.dialect_name} ne peut pas compiler la requête : {exc}"

    def _introspect(self) -> list[dict[str, Any]]:
        from sqlalchemy import inspect

        try:
            inspector = inspect(self._engine())
            names = sorted(inspector.get_table_names())
        except (ValueError, DataSourceUnavailable):
            raise
        except Exception as exc:
            raise DataSourceUnavailable(f"{self.dialect_name} injoignable ({self.source.name}) : "
                                        f"{_friendly_sql_error(exc)}") from exc
        tables = []
        for name in names:
            pk = set((inspector.get_pk_constraint(name) or {}).get("constrained_columns") or [])
            columns = [{
                "name": c["name"],
                "type": str(c["type"]),
                "nullable": bool(c.get("nullable", True)),
                "primary_key": c["name"] in pk,
                "default": str(c["default"]) if c.get("default") is not None else None,
            } for c in inspector.get_columns(name)]
            fks = []
            for fk in inspector.get_foreign_keys(name):
                for col, ref in zip(fk.get("constrained_columns") or [], fk.get("referred_columns") or []):
                    fks.append({"column": col, "references_table": fk.get("referred_table"), "references_column": ref})
            tables.append({"name": name, "columns": columns, "foreign_keys": fks})
        return tables


# ---------------------------------------------------------------------------
# MongoDB
# ---------------------------------------------------------------------------

def _match_forms(values: list[Any]) -> list[Any]:
    """Valeurs à chercher dans MongoDB : forme d'origine + forme texte/nombre (types souvent mélangés)."""
    out: list[Any] = []
    for v in values:
        out.append(v)
        if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()):
            out.append(int(v))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(str(int(v)) if float(v).is_integer() else str(v))
    return out


class MongoAdapter:
    family = "mongo"
    dialect = "mongodb"
    dialect_name = "MongoDB"

    def __init__(self, source: Source):
        self.source = source

    @property
    def is_server(self) -> bool:
        return bool(self.source.config.get("uri"))

    @property
    def target(self) -> dict[str, Any]:
        cfg = self.source.config
        if cfg.get("uri"):
            return {"uri": cfg["uri"], "database": cfg.get("database") or ""}
        path = self.source.file_path("file")
        if path is None:
            raise DataSourceUnavailable(f"Source {self.source.id} : export JSON manquant.")
        return {"file": str(path)}

    def known_collections(self) -> list[str]:
        return [c.get("name", "") for c in self.source.containers() if c.get("name")]

    def fields_by_collection(self) -> dict[str, list[str]]:
        return {c["name"]: [f.get("name", "") for f in c.get("fields", []) if f.get("name")]
                for c in self.source.containers() if c.get("name")}

    def test(self) -> None:
        if self.is_server:
            check_mongo_connection(self.target["uri"], self.target["database"])
        else:
            read_payload_file(Path(self.target["file"]))

    def analyze(self) -> dict[str, Any]:
        if self.is_server:
            payload, totals = read_live_mongodb(self.target["uri"], self.target["database"], limit=MONGO_SAMPLE_DOCS)
            docs = analyze_mongo_payload(payload, database_name=self.target["database"], totals=totals)
        else:
            drop_cached_engine(self.source.id)
            docs = analyze_mongo_payload(read_payload_file(Path(self.target["file"])), database_name=self.source.id)
        docs["database"] = "mongodb"
        return docs

    def key_values(self, collection: str, field: str, limit: int) -> list[Any]:
        rows = _aggregate(self.target, self.source.id, collection, [
            {"$match": {field: {"$ne": None, "$exists": True}}},
            {"$group": {"_id": f"${field}"}},
            {"$limit": int(limit)},
        ], max_rows=int(limit))
        return [r["_id"] for r in rows if not isinstance(r.get("_id"), (list, dict))]

    def count_matches(self, collection: str, field: str, values: list[Any]) -> int:
        if not values:
            return 0
        rows = _aggregate(self.target, self.source.id, collection, [
            {"$match": {field: {"$in": _match_forms(values)}}},
            {"$group": {"_id": f"${field}"}},
            {"$count": "n"},
        ], max_rows=1)
        return int(rows[0]["n"]) if rows else 0

    def check(self, collection: str, pipeline: list[dict[str, Any]]) -> str | None:
        known = self.known_collections()
        return collection_rejection_reason(collection, known) or pipeline_rejection_reason(pipeline, known)

    def execute(self, collection: str, pipeline: list[dict[str, Any]],
                max_rows: int | None = None) -> list[dict[str, Any]]:
        rows = execute_mongo(self.target, self.source.id, collection, pipeline, self.known_collections(),
                             max_rows or MAX_FETCH_ROWS)
        return [_clean_doc(r) for r in rows]


def _clean_doc(value: Any) -> Any:
    """Document MongoDB -> JSON simple (ObjectId, dates BSON, Decimal128)."""
    if isinstance(value, dict):
        return {k: _clean_doc(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean_doc(v) for v in value]
    name = type(value).__name__
    if name in ("ObjectId", "Decimal128", "Int64"):
        return str(value) if name != "Int64" else int(value)
    return clean_value(value)


# ---------------------------------------------------------------------------

def get_adapter(source: Source) -> SQLAdapter | MongoAdapter:
    if source.kind == "sqlite":
        return SQLiteAdapter(source)
    if source.kind in ("postgres", "mysql"):
        return SQLAlchemyAdapter(source)
    return MongoAdapter(source)


def forget_engine(source_id: str) -> None:
    """Ferme les connexions d'une source supprimée ou modifiée."""
    with _engines_lock:
        cached = _engines.pop(source_id, None)
    if cached:
        try:
            cached[1].dispose()
        except Exception:
            pass
    drop_cached_engine(source_id)


__all__ = ["get_adapter", "forget_engine", "normalize_sql_url", "clean_value", "SQLAdapter", "MongoAdapter",
           "SQLiteAdapter", "SQLAlchemyAdapter", "DIALECT_RULES"]
