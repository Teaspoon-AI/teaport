-- teaport download gate: the engine license keys it signs (teaport#474).
-- Applied by .github/workflows/worker-deploy.yml before each deploy, never by hand from a branch.
-- Additive only: a new table and new indexes, so the Worker before it still runs against
-- this schema (a rollback), and nothing here needs one.
-- What each column holds, and how long it is kept: docs/engine-license-data.md.

-- One row per license key (POST /api/license): its terms, the device it is bound to and
-- the record it was issued under. A renewal re-signs the same row (same license_id), so
-- revoking one id stops it for good, however often it was renewed. A device holds at most
-- one personal key per email address that is not released (the Worker's insert checks it).
-- Revoking a key, of any tier, is the device's: it gets no new key and no renewal of any
-- tier, under any email address, until the row is released. Revoking an acceptance (acceptances.revoked_at) revokes the personal
-- keys last issued under it for that person. Revoked keys count toward the person's cap
-- until they expire. No email and no name:
-- the key file holds none, and this row reaches the person only through acceptance_id.
-- No foreign keys: D1 enforces them, and the retention cron (the Worker before this one
-- included) must go on deleting acceptances and maker acceptances a license names.
CREATE TABLE licenses (
  license_id    TEXT PRIMARY KEY,           -- "TPL-" + 20 random Crockford base32 characters
  tier          TEXT NOT NULL CHECK (tier IN ('personal', 'appliance', 'commercial')),  -- commercial: recorded by hand, signed offline
  device        TEXT NOT NULL,              -- tpdev2-<32 hex>, from `voxtral --device-id`
  kid           TEXT NOT NULL,              -- the label of the key that signed it last
  engine_major  INTEGER NOT NULL,
  issued_at     INTEGER NOT NULL,           -- Unix seconds, as signed
  expires_at    INTEGER,                    -- Unix seconds, as signed; personal only
  acceptance_id TEXT,                       -- personal: the acceptance it was last issued under; appliance: its owner's, once linked (teaport#465)
  maker_id      TEXT,                       -- appliance: the maker acceptance that holds it now (one key each)
  first_maker_id TEXT,                      -- appliance: the maker acceptance it was first issued under; a move (a box
                                            -- provisioned again) never changes it: what a leak's cleanup sorts keys by
  created_at    TEXT NOT NULL,              -- ISO 8601, UTC: first issued
  signed_at     TEXT NOT NULL,              -- ISO 8601, UTC: last signed (an issue, a repeat or a renewal)
  revoked_at    TEXT,                       -- set by hand: no renewal, and (W2) on the revocation list; it sticks:
                                            -- the device (whatever this key's tier) gets no new key and no renewal
                                            -- of any tier, and a personal key counts toward its person's cap until
                                            -- it expires
  revoke_reason TEXT,
  released_at   TEXT                        -- set by hand: a personal key's slot freed (the owner asked, by email),
                                            -- or any revoked key's bar on its device lifted;
                                            -- it no longer counts or renews, and the device may get a new key
                                            -- (on a revoked row too: that lifts the revocation for the device)
);
-- One appliance key per maker acceptance, held by the database itself: two requests at once
-- cannot both write one.
CREATE UNIQUE INDEX licenses_maker ON licenses (maker_id) WHERE maker_id IS NOT NULL;
CREATE INDEX licenses_acceptance ON licenses (acceptance_id);   -- the 3-device cap, access and erasure
CREATE INDEX licenses_device ON licenses (device);
CREATE INDEX licenses_expires ON licenses (tier, expires_at);   -- the retention cron

-- Every maker acceptance that ever held an appliance key, and the key: issued under it, or
-- moved to it (a box provisioned again). Insert-only, written by the triggers below in the
-- same statement as the key's write, so no request can slip between the two. A record here
-- never issues or receives another key (the Worker checks it): a box provisioned again
-- leaves its old record holding nothing, and that record's id is still in the box's old
-- receipt, so without this anyone who can read it could mint a second, perpetual key for
-- other hardware. Kept for good: only ids, and the maker acceptance may be deleted by
-- retention while the key it held is still in use.
CREATE TABLE license_makers (
  maker_id   TEXT PRIMARY KEY,               -- a maker acceptance's id
  license_id TEXT NOT NULL,                  -- the key it held first
  at         TEXT NOT NULL                   -- ISO 8601, UTC: when it got it
);
CREATE TRIGGER licenses_maker_insert AFTER INSERT ON licenses WHEN NEW.maker_id IS NOT NULL
BEGIN
  INSERT OR IGNORE INTO license_makers (maker_id, license_id, at)
    VALUES (NEW.maker_id, NEW.license_id, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
END;
CREATE TRIGGER licenses_maker_update AFTER UPDATE OF maker_id ON licenses
  WHEN NEW.maker_id IS NOT NULL AND NEW.maker_id IS NOT OLD.maker_id
BEGIN
  INSERT OR IGNORE INTO license_makers (maker_id, license_id, at)
    VALUES (NEW.maker_id, NEW.license_id, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
END;

-- The 3-device cap counts a person's devices by their acceptances' email, lowercased and
-- trimmed, as SQLite's lower() and trim() do it (ASCII letters only): the Worker compares
-- it in SQL, so the address never reaches the Worker's code on this path.
CREATE INDEX acceptances_email_norm ON acceptances (lower(trim(email)));
