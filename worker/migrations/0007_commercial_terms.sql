-- teaport download gate: the Teaport Commercial License Terms a box's owner accepts at setup
-- with the Engine License, and, for a business, who accepted them for which company.
-- Applied by .github/workflows/worker-deploy.yml before each deploy, never by hand from a branch.
-- Additive only: five new columns, empty on every row, so the Worker before it still runs
-- against this schema (a rollback, which writes them empty), and the Worker after it names
-- them only when a request sets them (an installer's acceptance, and a box's setup from
-- before the terms, set none, and work against a schema without this).
-- What they hold, and how long they are kept: docs/engine-license-data.md.

-- The terms a box's setup showed beside the license: the version and SHA-256 its channel's
-- manifest names (engine.terms). Set only on an acceptance from a box's setup that sent them.
ALTER TABLE acceptances ADD COLUMN terms_version TEXT;
ALTER TABLE acceptances ADD COLUMN terms_sha256 TEXT;

-- A business owner's acceptance only (owner_use 'business', with the terms): the company the
-- terms are accepted for, and the name and role of the person who accepted them for it. Not
-- the `name` column: migrations/0002 blanked it, and it is for no one's name any more.
ALTER TABLE acceptances ADD COLUMN organization TEXT;
ALTER TABLE acceptances ADD COLUMN signer_name TEXT;
ALTER TABLE acceptances ADD COLUMN signer_role TEXT;
