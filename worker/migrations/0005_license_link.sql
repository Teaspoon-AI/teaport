-- teaport download gate: linking an appliance key to its owner's acceptance (teaport#465).
-- Applied by .github/workflows/worker-deploy.yml before each deploy, never by hand from a branch.
-- Additive only: one new column, empty on every row, so the Worker before it still runs
-- against this schema (a rollback), and nothing here needs one.
-- What it holds, and how long it is kept: docs/engine-license-data.md.

-- An appliance key's link secret: SHA-256 of the 32 random bytes POST /api/license returns
-- (as link_secret, base64url) when it first issues the key to a maker acceptance, or moves
-- it to a newer one (a box provisioned again: a new secret, and this replaced). Lowercase
-- hex. The secret itself is never stored: install.sh writes it to the box's
-- /etc/teaport/license-link.secret (root's alone), and POST /api/license/link takes it as
-- the proof that the request comes from the box itself, which license.json, readable by
-- the box's agent, cannot be. Empty: a key issued before this (or a personal or commercial
-- key), which links only by hand.
ALTER TABLE licenses ADD COLUMN link_secret_hash TEXT;
