-- teaport download gate: what an appliance's owner says the box is for, and a box's own id
-- for its acceptance request (teaport#465).
-- Applied by .github/workflows/worker-deploy.yml before each deploy, never by hand from a branch.
-- Additive only: two new columns, empty on every row, and an index on one, so the Worker
-- before it still runs against this schema (a rollback, which writes them empty), and the
-- Worker after it names them only when a request sets them (an installer's acceptance sets
-- neither, and works against a schema without this).
-- What they hold, and how long they are kept: docs/engine-license-data.md.

-- A box's setup asks its owner whether the box is for personal use or for a business, and
-- sends the answer here. Not in use_type: that column's CHECK (migrations/0001) takes
-- personal or licensed only, and widening it would take a table rebuild; and a licensed
-- acceptance needs a Teaspoon AI license id, which a box's owner has none of (the box's own
-- key is linked to its owner by POST /api/license/link, never by a field anyone can send).
-- So a setup's acceptance is use_type personal, with no license_id, and this says what the
-- owner chose. Empty for every acceptance that is not a box's setup (the installer's). It
-- licenses nothing and counts toward nothing: the 3-device cap counts personal license keys.
ALTER TABLE acceptances ADD COLUMN owner_use TEXT CHECK (owner_use IN ('personal', 'business'));

-- The sender's own random id for the request (a box's setup queues one with the email): a
-- request sent again after its answer was lost records no second row. Unique where set.
ALTER TABLE acceptances ADD COLUMN request_id TEXT;
CREATE UNIQUE INDEX acceptances_request ON acceptances (request_id) WHERE request_id IS NOT NULL;
