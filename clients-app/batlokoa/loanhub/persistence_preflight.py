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

# Permission preflight is intentionally separate from structural readiness.
# The exact rights below reflect the actual staged persistent stores. SELECT
# FOR SHARE requires UPDATE on one column of each locked relation; the link
# row itself must still be protected by RLS and separately reviewed policies.
# These are required/effective rights, not GRANT statements or a migration.
_RUNTIME_COLUMNS = {
    "customer_account_links": {
        "select": frozenset({"id", "issuer", "subject", "tenant_id", "borrower_id", "revoked_at"}),
        "update": frozenset({"revoked_at"}),
    },
    "customer_account_link_events": {},
    "customer_sessions": {
        "select": frozenset(COLUMNS["customer_sessions"]),
        "insert": frozenset({"id", "link_id", "central_sid", "token_sha256", "csrf_sha256", "expires_at"}),
        "update": frozenset({"revoked_at"}),
    },
    "customer_central_session_revocations": {
        "select": frozenset(COLUMNS["customer_central_session_revocations"]),
        "insert": frozenset({"central_sid"}),
    },
    "oidc_login_transactions": {
        "select": frozenset(COLUMNS["oidc_login_transactions"]),
        "insert": frozenset({"state_sha256", "encrypted_payload", "expires_at"}),
    },
    "customer_grants": {
        "select": frozenset(COLUMNS["customer_grants"]),
        "insert": frozenset({"link_id", "central_sid", "encrypted_payload", "expires_at"}),
        "update": frozenset({"encrypted_payload", "expires_at", "revoked_at"}),
    },
}
_ROLE_EXPECT = {
    "expected_identity": True, "original_identity": True, "can_login": True,
    "superuser": False, "create_db": False, "create_role": False,
    "replication": False, "bypass_rls": False, "inherit": False,
    "member_of_role": False, "owns_schema": False, "owns_database": False,
    "schema_usage": True, "schema_create": False, "schema_delegate": False,
    "database_create": False, "row_security_on": True,
}
_TABLE_PRIVILEGES = ("delete", "truncate", "trigger", "references", "maintain", "delegate")
_COLUMN_PRIVILEGES = ("select", "insert", "update", "references", "delegate")

ROLE_SQL = """SELECT r.rolname::text=$2 AS expected_identity,
                     current_user=session_user AS original_identity,
                     r.rolcanlogin AS can_login, r.rolsuper AS superuser,
                     r.rolcreatedb AS create_db, r.rolcreaterole AS create_role,
                     r.rolreplication AS replication, r.rolbypassrls AS bypass_rls,
                     r.rolinherit AS inherit,
                     EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members am
                              WHERE am.member=r.oid) AS member_of_role,
                     n.nspowner=r.oid AS owns_schema, d.datdba=r.oid AS owns_database,
                     pg_catalog.has_schema_privilege(r.oid,n.oid,'USAGE') AS schema_usage,
                     pg_catalog.has_schema_privilege(r.oid,n.oid,'CREATE') AS schema_create,
                     pg_catalog.has_schema_privilege(r.oid,n.oid,'USAGE WITH GRANT OPTION') AS schema_delegate,
                     pg_catalog.has_database_privilege(r.oid,d.oid,'CREATE') AS database_create,
                     pg_catalog.current_setting('row_security')='on' AS row_security_on
                FROM pg_catalog.pg_roles r
                JOIN pg_catalog.pg_namespace n ON n.nspname=$1
                JOIN pg_catalog.pg_database d ON d.datname=current_database()
                WHERE r.rolname=current_user"""

# has_*_privilege measures effective access, including PUBLIC and inherited
# ACLs; looking only for the direct GRANT in information_schema is inadequate.
# PostgreSQL 17 introduced MAINTAIN; avoid requesting it in older versions.
TABLE_PRIV_SQL = """SELECT c.relname::text AS relation,
                          c.relowner=r.oid AS owns_relation,
                          pg_catalog.row_security_active(c.oid) AS rls_active,
                          pg_catalog.has_table_privilege(r.oid,c.oid,'DELETE') AS "delete",
                          pg_catalog.has_table_privilege(r.oid,c.oid,'TRUNCATE') AS "truncate",
                          pg_catalog.has_table_privilege(r.oid,c.oid,'TRIGGER') AS "trigger",
                          pg_catalog.has_table_privilege(r.oid,c.oid,'REFERENCES') AS "references",
                          CASE WHEN pg_catalog.current_setting('server_version_num')::int>=170000
                               THEN pg_catalog.has_table_privilege(r.oid,c.oid,'MAINTAIN')
                               ELSE false END AS maintain,
                          (pg_catalog.has_table_privilege(r.oid,c.oid,'SELECT WITH GRANT OPTION')
                           OR pg_catalog.has_table_privilege(r.oid,c.oid,'INSERT WITH GRANT OPTION')
                           OR pg_catalog.has_table_privilege(r.oid,c.oid,'UPDATE WITH GRANT OPTION')
                           OR pg_catalog.has_table_privilege(r.oid,c.oid,'DELETE WITH GRANT OPTION')
                           OR pg_catalog.has_table_privilege(r.oid,c.oid,'TRUNCATE WITH GRANT OPTION')
                           OR pg_catalog.has_table_privilege(r.oid,c.oid,'TRIGGER WITH GRANT OPTION')
                           OR pg_catalog.has_table_privilege(r.oid,c.oid,'REFERENCES WITH GRANT OPTION')
                           OR CASE WHEN pg_catalog.current_setting('server_version_num')::int>=170000
                                   THEN pg_catalog.has_table_privilege(r.oid,c.oid,'MAINTAIN WITH GRANT OPTION')
                                   ELSE false END) AS delegate
                     FROM pg_catalog.pg_class c
                     JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                     JOIN pg_catalog.pg_roles r ON r.rolname=current_user
                     WHERE n.nspname=$1 AND c.relkind='r'
                       AND c.relname::text=ANY($2::text[])"""

COLUMN_PRIV_SQL = """SELECT c.relname::text AS relation, a.attname::text AS column_name,
                           pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'SELECT') AS "select",
                           pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'INSERT') AS "insert",
                           pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'UPDATE') AS "update",
                           pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'REFERENCES') AS "references",
                           (pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'SELECT WITH GRANT OPTION')
                            OR pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'INSERT WITH GRANT OPTION')
                            OR pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'UPDATE WITH GRANT OPTION')
                            OR pg_catalog.has_column_privilege(r.oid,c.oid,a.attnum,'REFERENCES WITH GRANT OPTION')) AS delegate
                      FROM pg_catalog.pg_class c
                      JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                      JOIN pg_catalog.pg_roles r ON r.rolname=current_user
                      JOIN pg_catalog.pg_attribute a
                        ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
                      WHERE n.nspname=$1 AND c.relkind='r'
                        AND c.relname::text=ANY($2::text[])"""


@dataclass(frozen=True)
class RuntimePermissionPreflight:
    catalog_available: bool
    unsafe_role: tuple[str, ...] = ()
    missing_relations: tuple[str, ...] = ()
    missing_access: tuple[str, ...] = ()
    excess_access: tuple[str, ...] = ()
    inactive_rls: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Scoped effective-ACL gate, not proof of RLS policy or release approval."""
        return self.catalog_available and not (
            self.unsafe_role or self.missing_relations or self.missing_access
            or self.excess_access or self.inactive_rls
        )


def evaluate_runtime_permissions(role, tables, columns):
    if role is None:
        return RuntimePermissionPreflight(False)
    unsafe = tuple(name for name, expected in _ROLE_EXPECT.items()
                   if role[name] is not expected)
    known_tables = {row["relation"]: row for row in tables}
    known_columns = {(row["relation"], row["column_name"]): row for row in columns}
    missing, excess, inactive = [], [], []
    for relation, spec in _RUNTIME_COLUMNS.items():
        row = known_tables.get(relation)
        if row is None:
            continue
        if row["owns_relation"] is not False:
            excess.append(relation + ":owner")
        if relation == "customer_account_links" and row["rls_active"] is not True:
            inactive.append(relation)
        for privilege in _TABLE_PRIVILEGES:
            expected = privilege == "delete" and relation == "oidc_login_transactions"
            if expected and row[privilege] is not True:
                missing.append(relation + ":" + privilege)
            elif not expected and row[privilege] is not False:
                excess.append(relation + ":" + privilege)
        for column in COLUMNS[relation]:
            col = known_columns.get((relation, column))
            if col is None:
                missing.append(f"{relation}.{column}:column")
                continue
            for privilege in _COLUMN_PRIVILEGES:
                expected = column in spec.get(privilege, ())
                code = f"{relation}.{column}:{privilege}"
                if expected and col[privilege] is not True:
                    missing.append(code)
                elif not expected and col[privilege] is not False:
                    excess.append(code)
        # A future column may be sensitive. Do not copy its name into an
        # operational report, or silently accept rights from a table-wide GRANT.
        if any(r == relation and col_name not in COLUMNS[relation]
               and any(col[p] is not False for p in _COLUMN_PRIVILEGES)
               for (r, col_name), col in known_columns.items()):
            excess.append(relation + ":unreviewed_column")
    return RuntimePermissionPreflight(
        True, unsafe, tuple(name for name in _RUNTIME_COLUMNS if name not in known_tables),
        tuple(missing), tuple(excess), tuple(inactive),
    )


async def inspect_runtime_permissions(pool, *, schema, expected_role):
    """Inspect the actual authenticated login's effective catalog rights.

    Pass a pool using the independently approved, non-owner runtime login;
    never substitute an administrative pool or SET ROLE. Run separately for
    each distinct connection identity used by persistent authentication.
    No borrower rows, DDL, role creation, privilege changes or credentials
    are returned. Scope is the six required relations and their schema.
    """
    if (not isinstance(schema, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema)
            or not isinstance(expected_role, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", expected_role)):
        raise ValueError("Invalid schema or runtime role name")
    try:
        async with pool.acquire() as conn:
            async with conn.transaction(isolation="repeatable_read", readonly=True):
                role = await conn.fetchrow(ROLE_SQL, schema, expected_role)
                tables = await conn.fetch(TABLE_PRIV_SQL, schema, list(COLUMNS))
                columns = await conn.fetch(COLUMN_PRIV_SQL, schema, list(COLUMNS))
        return evaluate_runtime_permissions(role, tables, columns)
    except Exception:
        return RuntimePermissionPreflight(False)

# Staff sessions use a separate, pinned synchronous psycopg store with an
# unqualified table name. Its real login/search_path must therefore be checked
# independently: a customer-pool preflight cannot establish staff readiness.
STAFF_RELATION = "staff_gateway_sessions"
STAFF_COLUMNS = {
    "session_digest": (BYTES, True), "key_id": (TEXT, True),
    "nonce": (BYTES, True), "encrypted_record": (BYTES, True),
    "issued_at": (STAMP, True), "expires_at": (STAMP, True),
}
STAFF_PATH_SQL = """SELECT pg_catalog.current_schemas(true)::text[] AS schemas,
                      pg_catalog.to_regclass('staff_gateway_sessions')::oid=(
                          SELECT c.oid FROM pg_catalog.pg_class c
                          JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname=%(schema)s AND c.relname='staff_gateway_sessions'
                            AND c.relkind='r') AS expected_relation,
                      pg_catalog.has_database_privilege(current_user,current_database(),'TEMP') AS temporary"""


@dataclass(frozen=True)
class StaffRuntimePreflight:
    catalog_available: bool
    unsafe_role: tuple[str, ...] = ()
    invalid_binding: tuple[str, ...] = ()
    invalid_structure: tuple[str, ...] = ()
    missing_access: tuple[str, ...] = ()
    excess_access: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        return self.catalog_available and not (
            self.unsafe_role or self.invalid_binding or self.invalid_structure
            or self.missing_access or self.excess_access
        )


def evaluate_staff_runtime(schema, role, path, structure, keys, tables, columns):
    if role is None or path is None:
        return StaffRuntimePreflight(False)
    unsafe = tuple(name for name, expected in _ROLE_EXPECT.items()
                   if role[name] is not expected)
    binding = []
    # The actual store uses its configured search_path; only the approved
    # relation may resolve. TEMP is unnecessary and enables table shadowing.
    if path["expected_relation"] is not True:
        binding.append("resolved_relation")
    if tuple(path["schemas"]) != ("pg_catalog", schema):
        binding.append("search_path")
    if path["temporary"] is not False:
        binding.append("temporary_schema")
    found = {r["column_name"]: (r["data_type"], r["not_null"])
             for r in structure if r["relation"] == STAFF_RELATION}
    invalid = [name for name, spec in STAFF_COLUMNS.items() if found.get(name) != spec]
    if not any(r["relation"] == STAFF_RELATION and r["kind"] == "p"
               and tuple(r["columns"]) == ("session_digest",) for r in keys):
        invalid.append("primary_key")
    missing, excess = [], []
    table = next((r for r in tables if r["relation"] == STAFF_RELATION), None)
    if table is None:
        invalid.append("relation")
    else:
        if table["owns_relation"] is not False:
            excess.append("owner")
        for privilege in _TABLE_PRIVILEGES:
            expected = privilege == "delete"  # pinned staff store revokes by DELETE
            if expected and table[privilege] is not True:
                missing.append(privilege)
            elif not expected and table[privilege] is not False:
                excess.append(privilege)
    rights = {r["column_name"]: r for r in columns if r["relation"] == STAFF_RELATION}
    for name in STAFF_COLUMNS:
        row = rights.get(name)
        if row is None:
            missing.append(name + ":column")
            continue
        for privilege in _COLUMN_PRIVILEGES:
            # issue inserts all six; resolve/revoke never read issued_at.
            expected = privilege == "insert" or (privilege == "select" and name != "issued_at")
            code = f"{name}:{privilege}"
            if expected and row[privilege] is not True:
                missing.append(code)
            elif not expected and row[privilege] is not False:
                excess.append(code)
    if any(name not in STAFF_COLUMNS and any(r[p] is not False for p in _COLUMN_PRIVILEGES)
           for name, r in rights.items()):
        excess.append("unreviewed_column")
    return StaffRuntimePreflight(True, unsafe, tuple(binding), tuple(invalid),
                                 tuple(missing), tuple(excess))


def inspect_staff_runtime(connect, *, schema, expected_role):
    """Read-only preflight using the actual synchronous staff connection.

    Does not create a schema, role, table, session or connection factory.
    Pass an independently approved factory for the isolated staff runtime;
    errors are redacted, and neither row contents nor credentials are read.
    """
    if (not callable(connect) or not isinstance(schema, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema)
            or schema == "pg_catalog" or not isinstance(expected_role, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", expected_role)):
        raise ValueError("Invalid staff preflight configuration")
    try:
        from psycopg.rows import dict_row
        with connect() as conn, conn.transaction():
            with conn.cursor(row_factory=dict_row) as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                def query(sql, value, *, one=False):
                    # Same reviewed catalog statements, with psycopg's named
                    # bound parameters instead of asyncpg's positional ones.
                    cursor.execute(sql.replace("$1", "%(schema)s").replace("$2", "%(value)s"),
                                   {"schema": schema, "value": value})
                    return cursor.fetchone() if one else cursor.fetchall()
                role = query(ROLE_SQL, expected_role, one=True)
                path = query(STAFF_PATH_SQL, None, one=True)
                relations = [STAFF_RELATION]
                structure = query(COLUMN_SQL, relations)
                keys = query(KEY_SQL, relations)
                tables = query(TABLE_PRIV_SQL, relations)
                columns = query(COLUMN_PRIV_SQL, relations)
        return evaluate_staff_runtime(schema, role, path, structure, keys, tables, columns)
    except Exception:
        return StaffRuntimePreflight(False)


# Authentication rows are deliberately not durable recovery evidence. A stale
# backup can resurrect a cookie or a consumed OIDC transaction. This probe is
# for a quarantined, write-quiescent recovery review only, never normal startup.
RECOVERY_EPHEMERAL = {
    "customer": ("customer_sessions", "oidc_login_transactions", "customer_grants"),
    "staff": (STAFF_RELATION,),
}
RECOVERY_RELATION_SQL = """SELECT c.relname::text
     FROM pg_catalog.pg_class c
     JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
     WHERE n.nspname=%s AND c.relname::text=ANY(%s::text[])
       AND c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
       AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_inherits i
                        WHERE i.inhparent=c.oid OR i.inhrelid=c.oid)"""


@dataclass(frozen=True)
class RecoveryStatePreflight:
    inspection_available: bool
    missing_relations: tuple[str, ...] = ()
    nonempty_relations: tuple[str, ...] = ()

    @property
    def ready(self):
        """Only proof that reviewed ephemeral relations are empty in the snapshot."""
        return self.inspection_available and not (self.missing_relations or self.nonempty_relations)


def inspect_recovery_state(connect, *, schema, scope):
    """Read-only, explicit empty-auth-state proof after a quarantined restore.

    Use a separately approved recovery verifier, with complete visibility of
    the required relations, while issuance is stopped. No contents or counts
    are returned. RLS-filtered reads must fail rather than report false empty.
    No connection factory, DDL, purge, key rotation or startup hook is provided.
    This does NOT certify preservation/freshness of account links or
    revocations, remote grant revocation, key custody, or release approval.
    """
    if (not callable(connect) or not isinstance(schema, str)
            or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", schema)
            or schema in ("pg_catalog", "information_schema")
            or not isinstance(scope, str) or scope not in RECOVERY_EPHEMERAL):
        raise ValueError("Invalid recovery preflight configuration")
    relations = RECOVERY_EPHEMERAL[scope]
    try:
        with connect() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            # This does not grant a bypass: PostgreSQL throws if an RLS policy
            # would limit rows to the current identity. Never hide that error.
            conn.execute("SET LOCAL row_security=off")
            names = {row[0] for row in conn.execute(
                RECOVERY_RELATION_SQL, (schema, list(relations))
            ).fetchall()}
            missing = tuple(name for name in relations if name not in names)
            if missing:
                return RecoveryStatePreflight(True, missing)
            nonempty = []
            for name in relations:
                # Schema was restricted above; relation is a fixed allowlist.
                row = conn.execute(f'SELECT EXISTS (SELECT 1 FROM "{schema}"."{name}")').fetchone()
                if row is None or type(row[0]) is not bool:
                    return RecoveryStatePreflight(False)
                if row[0]:
                    nonempty.append(name)
        return RecoveryStatePreflight(True, (), tuple(nonempty))
    except Exception:
        return RecoveryStatePreflight(False)


# Matching DSN text, schema names or OIDs alone cannot detect an independent
# cluster restored from a clone. This private pairing rehearsal additionally
# proves a transient database-local lock is observed by both drivers. Never
# run it automatically on startup or on a production connection.
PAIR_IDENTITY_SQL = """SELECT pg_catalog.current_database()::text AS database_name,
       d.oid::bigint AS database_oid, current_user::text AS effective_role,
       session_user::text AS login_role, pg_catalog.pg_is_in_recovery() AS in_recovery,
       pg_catalog.current_setting('transaction_read_only')='on' AS read_only
       FROM pg_catalog.pg_database d WHERE d.datname=pg_catalog.current_database()"""
PAIR_RELATIONS_SQL = """SELECT c.relname::text AS relation, c.oid::bigint AS relation_oid,
       n.oid::bigint AS schema_oid
       FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
       WHERE n.nspname=$1 AND c.relname::text=ANY($2::text[])
       AND pg_catalog.has_schema_privilege(current_user,n.oid,'USAGE')
       AND c.relkind='r' AND c.relpersistence='p' AND NOT c.relispartition
       AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_inherits i
                         WHERE i.inhparent=c.oid OR i.inhrelid=c.oid)"""
PAIR_LOCK_ASYNC = "SELECT pg_catalog.pg_try_advisory_xact_lock($1::bigint)"
PAIR_LOCK_SYNC = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s::bigint)"


@dataclass(frozen=True)
class StoragePairPreflight:
    """No catalog identifiers, DSNs, role names or lock challenge leave the probe."""
    ready: bool
    failure: str | None = None


def _pair_failure(identity, role):
    if identity is None:
        return "catalog_unavailable"
    if identity["effective_role"] != role or identity["login_role"] != role:
        return "login_identity"
    if identity["in_recovery"] is not False or identity["read_only"] is not True:
        return "transaction_or_replica"
    return None


def _pair_catalog(rows):
    found = {r["relation"]: (r["schema_oid"], r["relation_oid"]) for r in rows}
    if set(found) != set(COLUMNS) or len(rows) != len(COLUMNS):
        return None
    return found


async def inspect_storage_pair(pool, connect, *, schema, expected_async_role, expected_sync_role):
    """Explicit, isolated asyncpg/psycopg pairing rehearsal, not activation.

    Supply the exact approved pool and synchronous vault connection factory,
    already bounded by connection timeouts; both transactions are read-only.
    The only non-catalog operation is a randomly chosen nonblocking temporary
    advisory transaction lock. First the async connection acquires it; the
    synchronous connection must see it held, then acquire it immediately after
    the async transaction ends. Both locks release on transaction exit, even
    on failure. No durable rows, schemas, permissions or credentials change.
    The check is a point-in-time attestation of these two connections, not
    proof of future pool connections, role ACLs, key custody or release approval.
    This helper does not construct connections or activate a server. The
    explicit admitted factory can invoke it with its reviewed factories.
    """
    import secrets

    if (not callable(connect) or not callable(getattr(pool, "acquire", None))
            or any(not isinstance(x, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", x)
                   for x in (schema, expected_async_role, expected_sync_role))
            or schema in ("pg_catalog", "information_schema")):
        raise ValueError("Invalid storage pairing configuration")
    challenge = secrets.randbits(63)
    try:
        from psycopg.rows import dict_row
        # Keep the exact synchronous connection pinned through both phases;
        # reconnecting between phases could mask a load-balanced mismatch.
        with connect() as sync, sync.transaction():
            sync.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            sync.execute("SET LOCAL statement_timeout='3s'")
            with sync.cursor(row_factory=dict_row) as cursor:
                cursor.execute(PAIR_IDENTITY_SQL)
                sync_identity = cursor.fetchone()
                error = _pair_failure(sync_identity, expected_sync_role)
                if error:
                    return StoragePairPreflight(False, error)
                cursor.execute(PAIR_RELATIONS_SQL.replace("$1", "%s").replace("$2", "%s"),
                               (schema, list(COLUMNS)))
                sync_catalog = _pair_catalog(cursor.fetchall())
            if sync_catalog is None:
                return StoragePairPreflight(False, "relation_binding")

            async with pool.acquire() as connection:
                async with connection.transaction(isolation="repeatable_read", readonly=True):
                    await connection.execute("SET LOCAL statement_timeout='3s'")
                    async_identity = await connection.fetchrow(PAIR_IDENTITY_SQL)
                    error = _pair_failure(async_identity, expected_async_role)
                    if error:
                        return StoragePairPreflight(False, error)
                    async_catalog = _pair_catalog(await connection.fetch(
                        PAIR_RELATIONS_SQL, schema, list(COLUMNS)))
                    if async_catalog is None:
                        return StoragePairPreflight(False, "relation_binding")
                    if await connection.fetchval(PAIR_LOCK_ASYNC, challenge) is not True:
                        # Never wait or retry an unexpectedly held challenge.
                        return StoragePairPreflight(False, "challenge_unavailable")
                    if sync.execute(PAIR_LOCK_SYNC, (challenge,)).fetchone() != (False,):
                        return StoragePairPreflight(False, "lock_domain_mismatch")
                    if (async_catalog != sync_catalog or
                            any(async_identity[k] != sync_identity[k] for k in
                                ("database_name", "database_oid"))):
                        return StoragePairPreflight(False, "catalog_mismatch")
                # The async transaction ended while the same sync transaction
                # remained pinned. A genuine shared domain must now be free.
                if sync.execute(PAIR_LOCK_SYNC, (challenge,)).fetchone() != (True,):
                    return StoragePairPreflight(False, "challenge_release_unverified")
        return StoragePairPreflight(True)
    except Exception:
        return StoragePairPreflight(False, "inspection_unavailable")
