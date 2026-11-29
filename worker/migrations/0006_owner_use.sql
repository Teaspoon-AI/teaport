-- teaport download gate: what an appliance's owner says the box is for (teaport#465).
-- Applied by .github/workflows/worker-deploy.yml before each deploy, never by hand from a branch.
-- Additive only: one new column, empty on every row, so the Worker before it still runs
-- against this schema (a rollback, which writes it empty), and nothing here needs one.
-- What it holds, and how long it is kept: docs/engine-license-data.md.

-- A box's setup asks its owner whether the box is for personal use or for a business, and
-- sends the answer here. Not in use_type: that column's CHECK (migrations/0001) takes
-- personal or licensed only, and widening it would take a table rebuild; and a licensed
-- acceptance needs a Teaspoon AI license id, which a box's owner has none of (the box's own
-- key is linked to its owner by POST /api/license/link, never by a field anyone can send).
-- So a setup's acceptance is use_type personal, with no license_id, and this says what the
-- owner chose. Empty for every acceptance that is not a box's setup (the installer's). It
-- licenses nothing and counts toward nothing: the 3-device cap counts personal license keys.
ALTER TABLE acceptances ADD COLUMN owner_use TEXT CHECK (owner_use IN ('personal', 'business'));
