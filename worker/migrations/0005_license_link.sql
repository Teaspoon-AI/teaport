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

-- A link rotates the secret (POST /api/license/link): the box gets a new one, and the one it
-- presented stays valid here until the box shows the new one (its next link, sent at once),
-- so a box that could not write the new one is not locked out. Empty when no handover is
-- pending: then only link_secret_hash links, and a copy of an older secret links nothing.
ALTER TABLE licenses ADD COLUMN link_secret_prev_hash TEXT;

-- A recovery code's end (ISO 8601, UTC): set by hand with link_secret_hash, when support gives
-- a box's verified owner a one-time code to take back a link a copy of its secret won
-- (packaging/RELEASING.md, "Re-linking an appliance to its owner"). While it is set, the
-- current hash is that code's, and the Worker refuses it after this time; the link it makes
-- rotates the secret and empties this. Empty otherwise.
ALTER TABLE licenses ADD COLUMN link_recovery_expires TEXT;

-- How long link_secret_prev_hash stays valid (ISO 8601, UTC; set by a link): a handover
-- the box never confirms ends with it, so no older secret, a copy of one included, links
-- on for ever. While it is set, a handover is pending: the box's next link with the
-- current secret confirms it (both go empty). Empty otherwise.
ALTER TABLE licenses ADD COLUMN link_secret_prev_expires TEXT;
