"""Read-only catalog check for the integrated persistent customer login.

The pinned staging probe predates the encrypted grant table. Never treat its
three-migration success as readiness for the linked grant vault. This probe
does not create tables, read borrower rows, configure authentication or enable
a route. A caller must supply an independently reviewed pool; the integration
review uses only a disposable PostgreSQL instance.
"""
from dataclasses import dataclass
import re

UUID = "uuid"
TEXT = "text"
HASH = "character(64)"
STAMP = "timestamp with time zone"
BYTES = "bytea"

# Required column types and NOT NULL flags from the pinned four migrations.
# Additional harmless columns do not by themselves prove or disprove readiness.
COLUMNS = {
    "customer_account_links": {
        "id": (UUID, True), "issuer": (TEXT, True), "subject": (TEXT, True),
        "tenant_id": (UUID, True), "borrower_id": (UUID, True),
        "proof_sha256": (HASH, True), "consent_sha256": (HASH, True),
        "linked_at": (STAMP, True), "revoked_at": (STAMP, False),
    },
    "customer_account_link_events": {
        "id": (UUID, True), "link_id": (UUID, True),
        "event_type": ("character varying(16)", True),
        "actor_subject": (TEXT, True), "reason": (TEXT, True), "created_at": (STAMP, True),
    },
    "customer_sessions": {
        "id": (UUID, True), "link_id": (UUID, True), "central_sid": (UUID, True),
        "token_sha256": (HASH, True), "csrf_sha256": (HASH, True),
        "created_at": (STAMP, True), "expires_at": (STAMP, True),
        "revoked_at": (STAMP, False),
    },
    "customer_central_session_revocations": {
        "central_sid": (UUID, True), "revoked_at": (STAMP, True),
    },
    "oidc_login_transactions": {
        "state_sha256": (HASH, True), "encrypted_payload": (BYTES, True),
        "created_at": (STAMP, True), "expires_at": (STAMP, True),
    },
    "customer_grants": {
        "link_id": (UUID, True), "central_sid": (UUID, True), "encrypted_payload": (BYTES, True),
        "expires_at": (STAMP, True), "revoked_at": (STAMP, False),
    },
}

# Require actual indexed columns and foreign-key target/delete behavior,
# not merely a constraint name that could describe a different column.
# Tuples: relation, kind, ordered columns, target relation, target columns,
# delete behavior (a=NO ACTION, c=CASCADE).
KEYS = (
    ("customer_account_links", "p", ("id",), None, (), None),
    ("customer_account_links", "u", ("issuer", "subject"), None, (), None),
    ("customer_account_links", "u", ("tenant_id", "borrower_id"), None, (), None),
    ("customer_account_links", "u", ("proof_sha256",), None, (), None),
    ("customer_account_links", "u", ("consent_sha256",), None, (), None),
    ("customer_account_link_events", "p", ("id",), None, (), None),
    ("customer_account_link_events", "f", ("link_id",), "customer_account_links", ("id",), "a"),
    ("customer_sessions", "p", ("id",), None, (), None),
    ("customer_sessions", "u", ("token_sha256",), None, (), None),
    ("customer_sessions", "f", ("link_id",), "customer_account_links", ("id",), "a"),
    ("customer_central_session_revocations", "p", ("central_sid",), None, (), None),
    ("oidc_login_transactions", "p", ("state_sha256",), None, (), None),
    ("customer_grants", "p", ("link_id", "central_sid"), None, (), None),
    ("customer_grants", "f", ("link_id",), "customer_account_links", ("id",), "c"),
)

COLUMN_SQL = """SELECT c.relname::text AS relation, a.attname::text AS column_name,
                          pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                          a.attnotnull AS not_null
                   FROM pg_catalog.pg_class c
                   JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                   LEFT JOIN pg_catalog.pg_attribute a
                      ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
                   WHERE n.nspname=$1 AND c.relkind='r'
                     AND c.relname::text=ANY($2::text[])"""

KEY_SQL = """SELECT c.relname::text AS relation, k.contype::text AS kind,
                    ARRAY(SELECT a.attname::text
                          FROM pg_catalog.unnest(k.conkey) WITH ORDINALITY AS x(attnum, ord)
                          JOIN pg_catalog.pg_attribute a
                            ON a.attrelid=c.oid AND a.attnum=x.attnum
                          ORDER BY x.ord) AS columns,
                    dst.relname::text AS target, dn.nspname::text AS target_schema,
                    ARRAY(SELECT a.attname::text
                          FROM pg_catalog.unnest(k.confkey) WITH ORDINALITY AS x(attnum, ord)
                          JOIN pg_catalog.pg_attribute a
                            ON a.attrelid=dst.oid AND a.attnum=x.attnum
                          ORDER BY x.ord) AS target_columns,
                    CASE WHEN k.contype='f' THEN k.confdeltype::text ELSE NULL END AS on_delete
               FROM pg_catalog.pg_constraint k
               JOIN pg_catalog.pg_class c ON c.oid=k.conrelid
               JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
               LEFT JOIN pg_catalog.pg_class dst ON dst.oid=k.confrelid
               LEFT JOIN pg_catalog.pg_namespace dn ON dn.oid=dst.relnamespace
               WHERE n.nspname=$1 AND c.relkind='r' AND c.relname::text=ANY($2::text[])
                 AND k.contype IN ('p','u','f') AND k.convalidated AND NOT k.condeferrable
                 AND (k.contype='f' OR EXISTS (
                    SELECT 1 FROM pg_catalog.pg_index i WHERE i.indexrelid=k.conindid
                      AND i.indisvalid AND i.indisready AND i.indisunique AND i.indimmediate
                 ))"""


@dataclass(frozen=True)
class PersistencePreflight:
    catalog_available: bool
    missing_relations: tuple[str, ...] = ()
    invalid_columns: tuple[str, ...] = ()
    missing_keys: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Structural gate only: not operational approval or release readiness."""
        return self.catalog_available and not (
            self.missing_relations or self.invalid_columns or self.missing_keys
        )


def evaluate_catalog(schema, columns, constraints):
    found = {
        (row["relation"], row["column_name"]): (row["data_type"], row["not_null"])
        for row in columns
    }
    relations = {key[0] for key in found}
    invalid_columns = tuple(f"{relation}.{column}" for relation, expected in COLUMNS.items()
                            if relation in relations for column, spec in expected.items()
                            if found.get((relation, column)) != spec)
    found_keys = {
        (row["relation"], row["kind"], tuple(row["columns"]), row["target"],
         tuple(row["target_columns"]), row["on_delete"])
        for row in constraints if row["target"] is None or row["target_schema"] == schema
    }
    missing_keys = tuple(f"{relation}:{kind}({','.join(cols)})"
                         for relation, kind, cols, target, target_cols, delete in KEYS
                         if (relation, kind, cols, target, target_cols, delete) not in found_keys)
    return PersistencePreflight(
        True, tuple(name for name in COLUMNS if name not in relations), invalid_columns, missing_keys
    )


async def inspect_persistence_schema(pool, *, schema="public"):
    """Use only a read-only consistent catalog snapshot; redact connection errors."""
    if not isinstance(schema, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema):
        raise ValueError("Invalid schema name")
    try:
        async with pool.acquire() as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                columns = await conn.fetch(COLUMN_SQL, schema, list(COLUMNS))
                constraints = await conn.fetch(KEY_SQL, schema, list(COLUMNS))
        return evaluate_catalog(schema, columns, constraints)
    except Exception:
        # No raw DB error, host, schema inventory or credential is returned.
        return PersistencePreflight(False)
