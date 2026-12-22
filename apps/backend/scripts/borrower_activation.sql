CREATE TABLE IF NOT EXISTS borrower_portal_links (
 account_id uuid PRIMARY KEY REFERENCES company_borrower_accounts(id),
 company_id uuid NOT NULL,
 borrower_id uuid NOT NULL,
 user_id uuid NOT NULL REFERENCES users(id),
 issued_by uuid NOT NULL REFERENCES users(id),
 issued_at timestamptz NOT NULL DEFAULT now(),
 code_hash text UNIQUE,
 subject uuid UNIQUE,
 linked_at timestamptz,
 revoked_at timestamptz,
 revoked_by uuid REFERENCES users(id),
 UNIQUE(company_id, borrower_id),
 CHECK (subject IS NULL OR code_hash IS NULL)
);
CREATE TABLE IF NOT EXISTS borrower_portal_grants (
 digest text PRIMARY KEY,
 account_id uuid NOT NULL REFERENCES borrower_portal_links(account_id),
 sid uuid UNIQUE NOT NULL,
 expires_at timestamptz NOT NULL,
 revoked_at timestamptz
);
CREATE INDEX IF NOT EXISTS borrower_portal_grant_account ON borrower_portal_grants(account_id);
