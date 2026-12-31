# Engine license acceptance: the personal data it stores

Internal note (not published on the docs site). It exists so that the Teaport Engine
License and a privacy notice can describe this processing accurately. If the code changes,
change this note in the same PR. The code is `worker/src/index.js` (`accept()`, `token()`,
`factory()`, `license()` and the functions it calls, `link()`, `download()`, `expire()`),
`worker/migrations/`, `install.sh` (`eula_gate`, `eula_record`, `eula_keep_text`), and the
box's setup (`brain/teaport_brain/license_accept.py`, `license_link.py`, teaport#465).

## Where

Five tables in the Cloudflare D1 database `teaport-gate`, in Teaspoon AI's Cloudflare
account. The Worker `teaport-download-gate`, in front of get.teaspoon.tech's `/api/*`,
`/dl/engine/*` and `/dl/models/*`, writes them:

- `acceptances`: one row each time `install.sh` calls `POST /api/accept`. That happens once
  per box per license version, after the person has typed `accept` or passed
  `--accept-eula=<version>`, and again if the box loses its receipt. On a box the factory
  installed, the owner's acceptance at setup makes the row instead ("The owner's acceptance
  at setup").
- `downloads`: one row per download of a gated file (a GET; a HEAD request, or one for a
  file that does not exist, writes none). A resumed download is several rows.
- `maker_acceptances`: one row each time the factory station provisions a box
  (`POST /api/factory`). See "The factory's rows".
- `licenses`: one row per engine license key the Worker signs (`POST /api/license`,
  teaport#474). See "License keys".
- `license_makers`: one row per maker acceptance that ever held an appliance key (issued
  under it, or moved to it): its id, the key's `license_id` and when. Written by a trigger
  with the key's own write, and never changed.

## What an acceptance row holds

| Column | Content | Personal data? |
| --- | --- | --- |
| `id` | Random identifier (18 bytes, base64url). The box keeps the same value as `acceptance_id`. | Pseudonymous identifier |
| `created_at` | UTC timestamp from the server's clock | Yes, together with the rest of the row |
| `channel` | `stable` or `beta`: whose manifest named the license | No |
| `eula_version` | The license version accepted, such as `1.0` | No |
| `eula_sha256` | SHA-256 of the exact text accepted. The server only takes the current one. | No |
| `name` | Empty from the Worker deployed with migration 0002 on: it writes `''` whatever the installer sends, and 0002 blanks the names stored before. The column stays so a rollback to an earlier Worker still works; a later release drops it. | No, from then on |
| `email` | The email address the person typed or passed with `--email`. Not verified. | **Yes** |
| `use_type` | `personal` or `licensed` (an acceptance from a box's setup: always `personal`, with no `license_id`) | No |
| `license_id` | For licensed use: the Teaspoon AI license's ID | Linked to the licensee |
| `device_id` | SHA-256 of `teaport-device:` plus the box's `/etc/machine-id`. The machine ID itself is not sent. For an acceptance from a box's setup, it is the appliance serial's hash instead (SHA-256 of `teaport-appliance:` plus the serial, as in the factory's rows; see "The owner's acceptance at setup"). | Pseudonymous device identifier |
| `method` | `tty` (typed at the prompt, or accepted on the setup page) or `flag` (`--accept-eula=<version>`) | No |
| `installer` | The installer's git revision, such as `git:0123456789ab`, or `unknown`; for an acceptance from the setup page, `setup:` and the brain's revision, such as `setup:git:0123abcd` | No |
| `ip` | Public IP address of the request (`CF-Connecting-IP`). This is usually the network's address, not the box's. | **Yes** |
| `country` | Cloudflare's country for that IP address | Yes, with the rest |
| `user_agent` | The request's user agent, at most 200 characters (curl's) | No |
| `last_token_at` | When the box last got a download token for this acceptance | Yes, with the rest |
| `revoked_at` | Empty. Set only by hand, to revoke an acceptance. | No |
| `owner_use` | Only for an acceptance from a box's setup (migrations/0006): `personal` or `business`, what the owner said the box is for. Empty otherwise. It needs and takes no `license_id`, licenses nothing, and counts toward nothing (the 3-device cap counts personal keys). | Yes, with the rest |
| `request_id` | Only for an acceptance whose sender set one (a box's setup, migrations/0006): a random id the box made for that request, so the same request sent again (its answer lost) records no second row. Unique. | No |
| `terms_version` | Only for an acceptance from a box's setup that showed the Teaport Commercial License Terms (migrations/0007): the version of the terms accepted with the license, such as `1.0`. Empty otherwise (an installer's acceptance, or a box's setup from before the terms). | No |
| `terms_sha256` | With `terms_version`: SHA-256 of the exact terms text accepted. The server only takes the current one, the channel manifest's `engine.terms`. | No |
| `organization` | Only for a business owner's acceptance of the terms (`owner_use` `business`, with the terms): the company name the owner typed (no control or text-direction characters, as for the next two). Not verified. At most 120 characters. | Yes, with the rest (it identifies the person's employer) |
| `signer_name` | With `organization`: the name of the person who accepted the terms for the company, as typed (no control or text-direction characters). At most 80 characters. Not the `name` column, which stays empty. | **Yes** |
| `signer_role` | With `organization`: that person's role, as typed, such as `Director`. At most 80 characters. | Yes, with the rest |

## What a download row holds

`at` (UTC), `acceptance_id` (an acceptance's or a maker acceptance's id, or `ci` for the
publish workflow's check, or `open` for a download without a token while the gate is
open: `GATE = "open"`, the switchover or the way back), `key` (which file),
`range_start` (where a resumed download started), `status` (the HTTP status), `ip` and
`country`. So the record shows which files an acceptance downloaded, when, and from where.

## The factory's rows

The factory installs the engine on each box before it ships, as Teaspoon AI on its own
hardware (teaport#464). The box's owner is to accept the license later, at setup
(teaport#465, "The owner's acceptance at setup"), so the factory records no one's acceptance. Instead, as it
provisions each box, the station records a maker acceptance:

| Column of `maker_acceptances` | Content | Personal data? |
| --- | --- | --- |
| `id` | `maker-` and 18 random bytes (base64url). The box keeps it in its receipt. | See below |
| `created_at` | UTC timestamp from the server's clock | See below |
| `device_id` | SHA-256 of `teaport-appliance:` plus the appliance serial the station assigned the box, as the station computes it (the Worker cannot check how it was made). The serial itself is not sent, but the hash hides it from nobody: serials follow a simple pattern (a date and a number for the day), so anyone with a row or a log line can find the serial by trying them all, in seconds. Treat it as the serial. It is not the `device_id` of an acceptance made with `install.sh` (from `/etc/machine-id`), so the two do not match; the owner's acceptance at setup (teaport#465) sends this one, so it does. | See below |
| `installer` | The installer revision the box will run, such as `git:0123456789ab` | No |
| `ip`, `country` | The station's public IP address, and Cloudflare's country for it | No (the factory's); a row written with a leaked `FACTORY_TOKEN` holds someone else's |
| `user_agent` | The station's user agent, at most 200 characters | No |
| `mark` | Which `FACTORY_TOKEN` recorded it: an HMAC of the secret keyed with `TOKEN_KEY`, not the secret | No |
| `last_token_at` | When the box last got a download token with it | See below |
| `revoked_at` | Empty. Set only by hand, to revoke it. | No |

The box's downloads are `downloads` rows with its `id`. A maker acceptance gets download
tokens for `MAKER_MAX_DAYS` (3, in `worker/wrangler.toml`) after it is recorded, whatever
the license's version: long enough for the box's first-boot install at the factory.

When they are written, these rows describe Teaspoon AI's own unsold hardware on Teaspoon
AI's network: nobody's personal data. Two exceptions. A leak: rows recorded with a leaked
`FACTORY_TOKEN`, and the downloads made with them, hold the IP address and country of
whoever used it. And a box that leaves the factory with its maker receipt (the seal is to
remove it: packaging/RELEASING.md, "Worker secrets"): within `MAKER_MAX_DAYS` of its
provisioning, its owner's engine downloads are recorded under the maker's id, with the
owner's IP address and country. After the box is sold, its `device_id` can be linked to its owner:
through Teaspoon AI's sales records (serial to buyer), and through the owner's acceptance
which sends the same `device_id` (teaport#465). From then on, treat them as the
box's serial, and so as personal data of its owner. What they are for: which engine files
Teaspoon AI installed on which box, when (support, warranty, and the provenance of what
shipped), and spotting a leaked `FACTORY_TOKEN` (records from outside the factory, or for
boxes it never built: packaging/RELEASING.md, "Worker secrets"). Lawful basis, if GDPR
applies once they are linkable: the legitimate interest in those purposes (Art. 6(1)(f));
there is no contract with the owner behind them.

## License keys

After the engine is downloaded, the box asks for its engine license key (`POST
/api/license`), and later renews it. The request carries ids only: the acceptance's `id`
(personal use) or the maker acceptance's (a box at the factory), or the key's
`license_id` (a renewal), and the box's `tpdev2` device id. Never audio, transcripts or
conversations, and no email address or name. The Worker answers with the key,
`license.json`, and records it.

What sends it, on the box (teaport#474 I1): `brain/teaport_brain/license_key.py`, as root,
run by `install.sh` after the engine download (a full run, `--only engine`, `--only
license`), every day by `teaport-license-renew.timer`, and by `teaport update` after every
run. The body is exactly one of `{acceptance_id, device}` (an acceptance made with
`install.sh`; a setup's acceptance never asks for a key), `{maker_id, device}` (the factory
receipt) or `{license_id, device}` (the key the box holds; after a license change, the
receipt's newer `{acceptance_id, device}` once more). `device` is what `voxtral --device-id`
prints on the box. Nothing else goes in it, and it goes only to the license server built into
the helper (`https://get.teaspoon.tech/api`). A commercial key, installed by hand with
`install.sh --license-file`, is checked by the engine on the box and never sent anywhere.

| Column of `licenses` | Content | Personal data? |
| --- | --- | --- |
| `license_id` | `TPL-` and 20 random characters. It is in the key file. | Pseudonymous identifier |
| `tier` | `personal` or `appliance` (`commercial`: recorded by hand) | No |
| `device` | The box's `tpdev2` id, from `voxtral --device-id`: a hash of its GPU's UUID and its Jetson module's serial. It is in the key file, which works on that device only. | Pseudonymous device identifier |
| `kid` | Which signing key signed it last, such as `prod-online-2026-12` | No |
| `engine_major` | The engine major version it is for | No |
| `issued_at`, `expires_at` | When it was signed, and (personal keys) when it expires, a year later. As in the key file. | Yes, with the rest |
| `acceptance_id` | A personal key: the acceptance it was last issued or renewed under. An appliance key: empty until its owner's acceptance is linked to it (`POST /api/license/link`, "Linking the owner"), then that acceptance's id; a later link (a resale) replaces it, and a move to a newer maker acceptance empties it. The only record of an appliance's owner. | The link to the person |
| `maker_id` | An appliance key: the maker acceptance that holds it now (it moves when the box is provisioned again) | As "The factory's rows" |
| `first_maker_id` | An appliance key: the maker acceptance it was first issued under. A move never changes it; a leak's cleanup sorts keys by it. | As "The factory's rows" |
| `created_at`, `signed_at` | When it was first issued, and last signed (an issue, a repeat or a renewal) | Yes, with the rest |
| `revoked_at`, `revoke_reason` | Empty. Set only by hand, to revoke the key (no renewal; and the revocation list, once it exists). | No |
| `link_secret_hash` | An appliance key: SHA-256 of its link secret (migrations/0005), the 32 random bytes the Worker answers once, with the key's first issue, its move to a newer maker acceptance, or a link (each replaces it: every link rotates the secret). Not the secret, which only the box keeps (`/etc/teaport/license-link.secret`). Empty for other keys, and for appliance keys issued before 0005 (those are linked by hand). | No |
| `link_secret_prev_hash` | An appliance key: during a link's handover, the hash of the secret the box presented (a recovery code too), still valid until the box shows the new one (its next request, sent at once) or `link_secret_prev_expires`, whichever comes first; then empty. | No |
| `link_secret_prev_expires` | An appliance key: while a handover is pending, its end (UTC, a day after the link): after it the previous secret links nothing. Empty once the box confirms. An empty or unreadable end counts as past. | No |
| `link_recovery_expires` | An appliance key: when support set a one-time recovery code as its secret (packaging/RELEASING.md), the code's end (UTC, 24 hours on, by the database's own clock). The code links once, before it; the link empties this, and the code then stays only as the previous secret (`link_secret_prev_hash`), until the box confirms or `link_secret_prev_expires`. Empty otherwise; an empty or unreadable end counts as past. | No |
| `released_at` | Empty. Set only by hand, when the owner asks (by email) to free a personal key's device slot: the key no longer counts toward the cap or renews, and the device may get a new key. On a revoked row of any tier, it lifts the bar on the device. | No |

A row holds no email address. The person behind a personal key is found through
`acceptance_id`, in `acceptances`; the 3-device cap compares the email addresses of those
acceptances inside the database (trimmed, ASCII letters lowercased), and the Worker's code never
reads them. A renewal signs the same row again: it keeps its `license_id`, and records
the new dates and `kid`.

A personal key renews only while its acceptance is of the current license version, as a
new key is issued only then. After a license change, a renewal gets 409 `eula_changed`
(the same answer as the acceptance's own request), and nothing is written. The box keeps
the key it has, which runs until it expires and then for the engine's 30-day grace
(teaport#474 E2), while teaport asks for the new license to be accepted (I2). That new
acceptance gets the same key again (same `license_id`, another year), and renewals go on
from it. Appliance keys come with the box and renew whatever the license version (no
personal acceptance stands behind them; the owner's link, teaport#465, is checked against
the current license only when it is made, "Linking the owner").

Revocations stick, as far as an email address that is not verified allows:
- **Revoking a key bars the device**, whatever the key's tier (`personal`, `appliance` or
  `commercial`) and whatever the email address. While the device holds a revoked row that
  is not released, it gets no new key and no renewal of any tier: no personal key under
  whatever address anyone asks next (the same one written another way, a `+` variant, an
  unrelated one), no renewal of another person's key on it, and no appliance key, new,
  asked for again or renewed. So a box whose appliance key was revoked (a stolen
  appliance, say) cannot switch to a personal key, nor a device whose personal key was
  revoked to an appliance one. Releasing that row (`released_at`) lifts the bar; a box
  that comes back to the factory after a revocation is released by staff before it is
  provisioned again.
- **Revoking an acceptance** (`acceptances.revoked_at`) blocks the person: the personal keys
  last issued under it no longer renew, and their devices get no key under that address,
  even after the person accepts again. (Under another address they can, as for any new
  person: the email address is not verified.)
- **Revoked keys still count** toward the address's 3-device cap until they expire, the
  keys of a revoked acceptance too. Revoking for abuse leaves the person, under that
  address, with what they already held, until it expires; accepting again starts no new
  cap.
- **Freeing a device's slot** is `released_at`, not a revocation: the key no longer counts
  or renews, and the device may get a new key.

An appliance key goes to the first device that asks with a live maker acceptance's id
(design §6): the factory box, at its first boot. The id is on that box only, in its receipt,
for at most `MAKER_MAX_DAYS` (the seal removes it); whoever else held it in that time could
take the key for another device, and the factory box would then be refused
(`maker_device`), which shows.

A box provisioned again gets a new maker acceptance, but keeps its key: when the new record
asks for a key from a device that holds a live appliance key (not revoked, not released)
under an older maker acceptance of the same box (the same `device_id`, its serial's hash),
that key moves to the new record, with the same `license_id`, its `maker_id` updated and
signed again. An older record already deleted by retention counts as the same box's. A
record for another serial never takes it (403 `maker_serial`, nothing written): otherwise a
leaked `FACTORY_TOKEN` and a box's `tpdev2` could move its key onto a made-up record, and
revoking that record would then stop the real box's renewals. A leaked `FACTORY_TOKEN`
still mints appliance keys for made-up boxes, and a made-up record for a box's own serial
(serials are guessable, "The factory's rows") can take its key. After a leak, the secret
is rotated and the suspect maker acceptances revoked first (no mint, move or renewal goes
on under a revoked one); then their keys are sorted, the made-up ones revoked and the real
ones given back to their boxes' own records (packaging/RELEASING.md, "Worker secrets",
`FACTORY_TOKEN`, "Cleaning up after a leak"). A box whose module or serial
was swapped needs staff: they release its old key (`released_at`), and the new record gets
a new one. It moves in one statement, so of
records asking at once the newest ends up with it, and it never moves back to an older one
(which gets 409 `maker_superseded`). A device with no live appliance key gets a new one.
A maker acceptance that ever held a key (`license_makers`) never issues or receives
another (403 `maker_spent`): a box provisioned again leaves its old record holding
nothing, and that record's id is still in the box's old receipt, which the box's agent can
read, so without this rule anyone with it could mint a second, perpetual key for other
hardware. A box whose key was released gets its next key under its next record.
The device bar above still holds: a key on a device with a revoked row moves nowhere. Nothing else about the box is sent or recorded, and the request's
IP address, country and user agent are not stored for it (Workers Logs may still keep
them, below).

The key file, `license.json`, holds the same terms: `license_id`, `tier`, `device`, the
dates, `engine_major`, `kid`, and the signature. No email address and no name, so a key
file that leaks exposes no one; it traces back only through this table.

## The owner's acceptance at setup

Decided by the product owner (2026-11-29, "keep as built"):
- A Teaport appliance comes with a Commercial License (EULA v2 §3.2): its appliance key,
  the `licenses` row of tier `appliance`.
- The owner's acceptance at setup is `use_type` `personal` with no `license_id`, and
  `owner_use` (`personal` or `business`), what the owner says the box is for.
- Who owns an appliance is recorded only by the authenticated link: the key's
  `acceptance_id`, set by `POST /api/license/link` with the box's own secret (or by
  support's re-link, packaging/RELEASING.md).

A box the factory installed ships with no one's acceptance of the license. Its owner accepts
it at setup (teaport#465): on the box's setup page or in its Settings, they read the whole
text, type their email address and tick that they accept. The box (a root helper,
`license_accept.py`) then calls `POST /api/accept` itself, as `install.sh` does, so the row
holds what any acceptance holds, with these values: `method` `tty`, `installer` `setup:` and
the brain's revision, `device_id` the appliance serial's hash (the same as its maker
acceptance's, "The factory's rows"; a box without an appliance serial sends the machine id's,
as `install.sh` does), `use` `personal` with no `license_id` (the one use
`POST /api/accept` takes without one), and `owner_use`, `personal` or `business`, as the owner
chose: the step asks. Not a `use_type` of its own: that column's CHECK (migrations/0001) takes
`personal` or `licensed` only, widening it needs a table rebuild, and `licensed` needs a
Teaspoon AI license id, which a box's owner does not have. The Worker takes `owner_use` only
with `use` `personal`, no `license_id`, and an `installer` of `setup:...`.
With the license, the setup page shows the Teaport Commercial License Terms, and the owner
accepts both with one button. The row then also holds `terms_version` and `terms_sha256`, the
terms shown (the Worker takes them only with `owner_use`, and only the channel manifest's
`engine.terms`). A business owner also types the company's name and their own name and role,
and confirms they are authorized to accept the terms for the company: the row holds
`organization`, `signer_name` and `signer_role`, all three or none, and only with `owner_use`
`business` and the terms. A home owner's acceptance names no one but the email. A box's setup
from before the terms sends none of these, and is recorded as before. The terms are recorded,
not checked again: a later version of them asks no owner to accept again (their section 9.1),
so `POST /api/token` and renewals look only at the license. The box's appliance key's `license_id` is never sent
with it: `POST /api/accept` is open to anyone and cannot check it, so it would make
`acceptances.license_id` a link between an email address and a key that anyone could claim.
The request goes to `https://get.teaspoon.tech/api` only, which the box's helpers have built
in. Offline (the setup page has no internet), the box keeps the email until it is online,
then sends it; the row's `created_at`, `ip` and `country` are then those of that later
request. The owner accepts once per setup, or again in place of the first ("Not you?", while
the box shows that acceptance's email masked) until the owner's login exists (after it, only
an administrator, with `sudo`) and never after the link; each is a row of its own, and only
the linked one is the owner's. A wrong link is fixed by hand (packaging/RELEASING.md,
"Re-linking an appliance to its owner"). A resale is a new setup, whose acceptance is a new
row.

## Linking the owner

The appliance key holds no personal data, so its owner is recorded against it instead:
`POST /api/license/link`, from the box (`license_link.py`, as root, to
`https://get.teaspoon.tech/api` only), with the owner's
acceptance `id`, the key's `license_id` and `device`, and the box's link secret. The Worker
checks the secret against `link_secret_hash` (the key file holds no secret, and the box's
agent can read it), and the acceptance as `/api/token` does, then writes the acceptance's
`id` into the key's `acceptance_id`, and rotates the link secret: the answer carries a new
one, whose hash replaces the old (kept as `link_secret_prev_hash` until the box shows the new
one), so a copy of an older secret links nothing. Nothing else is written: no IP address, country, user
agent or time of the link is stored (Workers Logs may still keep them, below). A link to the
acceptance already linked changes nothing; a link to another (a resale: the new owner's
setup) replaces it, so the row then leads to the new owner only. A box provisioned again at
the factory (its key moved to a new maker acceptance, with a new link secret) is unlinked by
the move: `acceptance_id` is emptied, and the next owner links it at their setup. The
previous owner's acceptance row stays, for its own retention. A box whose link secret was
lost (a reflash) is linked by hand, through support.

`licenses.acceptance_id`, set only by this link, is the only record of who owns an appliance:
the link alone proves that the box itself asked (its secret). An acceptance row says only who
accepted the license; any `license_id` or `device_id` in it is what the request said.

## What is not stored

No name, from the Worker deployed with migration `0002_drop_acceptance_name.sql`. Earlier
installers asked for one and earlier Workers stored it; counsel advised dropping it, since
an unverified typed name adds nothing to the email, the use and the accepted text's hash.

- That Worker discards any name an installer sends. `install.sh` no longer asks for one or
  sends one; `--name` and `TEAPORT_NAME` are taken and ignored, so older scripts keep
  working. A box that cloned `main` before this change still sends one, which is discarded.
  No release tag's installer has the acceptance flow.
- 0002 blanks the names stored before it. They stay recoverable through D1 Time Travel
  until its restore window has passed (30 days on Workers Paid, 7 on Free).
- A rollback to an earlier Worker stores names again, and D1 records 0002 as applied, so it
  will not run again by itself. After rolling forward, blank them by hand:
  `UPDATE acceptances SET name = '' WHERE name <> ''`. Since this installer sends no name,
  such a rollback also makes every fresh install fail: do not roll back past that Worker.
- A box set up before this change may still hold the name in its own receipt (On the box,
  below); that copy is the owner's and never leaves the box.

Also not stored: the box's hostname or local user, the manifest, the request bodies of downloads, and the
token itself (it is signed, not stored); for a license key, the IP address, country and user
agent of the request. A new token for an existing acceptance
(`POST /api/token`) writes no row; it only updates `last_token_at`.

## On the box

`install.sh` keeps a copy in `/var/lib/teaport/eula-accepted.json`, readable only by root
(mode 600). It holds the version, the hash, the box's timestamp, the local run user, the
method, the acceptance `id`, the server's URL, the email, the use, and the license ID for
licensed use. Next to it, the installer keeps the accepted text as `EULA-v<version>.txt`.
Neither file leaves the box, apart from the `id`, which the box sends to get a new token.
A box being installed at the factory has, instead, the receipt its factory agent wrote (the seal
removes it before the box ships): `"method": "factory"` and the maker acceptance's `id`,
nothing else: no license version, name or email, and no license text.
The engine license key is `/etc/teaport/license.json` (written by `install.sh`,
teaport#474): the key's terms and signature, as in "License keys", and no personal data
beyond its `license_id` and `device`. It leaves the box only as those two ids, in a
renewal or a link. Beside it, `/etc/teaport/license-link.secret` (root's, 0600), the link
secret: it leaves the box only in `POST /api/license/link`.
`/var/lib/teaport/license-key.json` (root's, 0600) says what the box's last ask for its key
got: the state, the server's error code and message (which name Teaspoon AI's licensing
contact, never the owner), the `license_id`, tier and expiry, and on a factory box the
maker acceptance's `id`, the `license_id` its link secret was written for, and the secret's
SHA-256 (not the secret). `/var/lib/teaport/license-key-status.json` (0644) is the same
without the maker acceptance and the hash, for `teaport status`. No email address and no
secret in either.
A factory box's owner's acceptance at setup is kept in the same receipt,
`/var/lib/teaport/eula-accepted.json` (`"method": "setup"`, the `id`, the email, the use and
`owner_use`, and, with the terms, their version and hash and a business owner's company, name
and role), with the accepted text beside it, which the factory install keeps
there for the setup page. While the box is offline, the email waits in
`/var/lib/teaport/eula-queued.json` (root's, 0600) and is removed once sent. After the link,
`/var/lib/teaport/license-link.json` (root's, 0600) holds the acceptance `id` and the
`license_id` it linked, and no email; `/var/lib/teaport/license-handover` (root's, 0600, ids
only) marks a link whose handover the box has not yet confirmed, so its timer sends the
confirm, after setup too.

## Who else sees it

- **Cloudflare** hosts the database and the Worker, and acts as Teaspoon AI's processor.
- **Workers Logs** (observability is on in `worker/wrangler.toml`). For each request the
  Worker handles, Cloudflare keeps an invocation log that "contains details such as the
  Request, Response, and related metadata", enriched with "information available to
  Cloudflare in the context of the invocation"; for a request, the log's message is its
  method and URL
  ([Workers Logs](https://developers.cloudflare.com/workers/observability/logs/workers-logs/)).
  That page does not list the fields and says nothing about redacting any, so assume the
  request's headers are among them: the client's IP address, the user agent, and, on a
  download, the `Authorization` header with the download token or `CHECK_TOKEN`, and on
  `POST /api/factory` the station's `FACTORY_TOKEN`. Nor does
  it say whether the request body is recorded. The Worker itself writes nothing to the
  logs (it has no `console.log`); the email (and, from an older `install.sh`, a name the
  Worker discards) travel only in the body of
  `POST /api/accept`. The bodies of `POST /api/token` and `POST /api/license` carry an
  acceptance's `id`, which gets download tokens, if the logs keep bodies; the body of
  `POST /api/license/link` carries one too, and the box's link secret. Setting `invocation_logs = false` under `[observability.logs]` turns
  the invocation logs off.

## How long

- **D1 rows:** 7 years after `created_at` (acceptances, maker acceptances) or `at`
  (downloads). Then the
  Worker's daily cron deletes them (`RETENTION_DAYS = "2557"` in `worker/wrangler.toml`).
  An acceptance's downloads go with it, even recent ones, so no download row outlives the
  acceptance it names; a maker acceptance's go with it the same way.
  Seven years outlasts the usual limitation periods for a contract claim. After an
  acceptance is deleted, the box's next token request gets "unknown acceptance", and the
  installer asks for acceptance again.
  If the period changes, change `RETENTION_DAYS` and this note together.
  The factory's rows follow the same period today. They prove no contract, so counsel may
  want a shorter one for them (a box's warranty, say); that would need a retention
  setting of their own.
- **License keys:** a personal key's row, `RETENTION_DAYS` (7 years) after it expired:
  then the daily cron deletes it. While it is in force or renewing, it stays; a key whose
  acceptance is deleted (by this cron; an erasure request keeps it, below) is no longer renewed, and its box asks
  for acceptance again. So a key's row can outlive its acceptance by up to 8 years (the
  acceptance goes 7 years after it was made, the key's row 7 years after the key expired):
  it then names an acceptance that is gone, and holds only the device id, the dates and
  the ids. Access and erasure find those rows by device (below). Appliance and commercial keys never expire, so their rows are kept
  for as long as the key can be in use: a renewal needs the row, and a revoked key must
  stay on the revocation list. They hold personal data only once linked to an owner
  (teaport#465, "Linking the owner"), or through the factory's rows. `link_secret_hash` stays
  with its row, and is not personal data.
- **`license_makers`:** kept for good. Its rows hold only ids and a time, and must
  outlive the maker acceptances they name (deleted by retention), so a record's id can
  never get a key again.
- **Workers Logs:** Cloudflare's retention for the plan: 3 days on Workers Free, 7 days
  on Workers Paid (the same page).
- **The box's copy:** until the box is wiped. It is the owner's own record.

## Why (for the privacy notice)

- **Purpose:** proof that this person accepted this exact license text, when, and for which
  use, and which files were downloaded under that acceptance. On a box, also which
  Commercial License Terms they accepted with it, and for a business owner, which company
  is the party to them and who accepted them for it. The record also lets Teaspoon
  AI enforce the license, including organizational use without a commercial license. The
  license key rows record which keys were issued, to which device, under which acceptance:
  they enforce the 3-device limit on personal use, let a key renew or be revoked, and
  trace a key file back to its acceptance. The
  engine downloads only after acceptance, except the factory's install of Teaspoon AI's own
  boxes ("The factory's rows").
- **Lawful basis (if GDPR applies):** entering into and performing the license contract
  (Art. 6(1)(b)). The legitimate interest in establishing and defending legal claims
  (Art. 6(1)(f)) also applies.
- **Not used for:** marketing or analytics. The email address is not added to any mailing
  list. Using it for anything other than the license would need its own notice and, for
  marketing, consent.
- **Access requests:** find the person's rows by `email` (and, for a person who accepted the
  terms for a company, by `signer_name` and `organization` too), and their downloads by those
  rows' `id`. For a box bought from Teaspoon AI, also compute its factory `device_id` from
  its serial (SHA-256 of `teaport-appliance:` plus the serial), then find its
  `maker_acceptances` rows by that `device_id`, and their downloads by their `id`.
  License keys, in two steps. (1) The `licenses` rows whose `acceptance_id` is one of the
  person's acceptances (and, for a box from Teaspoon AI, whose `maker_id` is one of its
  maker acceptances). (2) The rows that outlived their acceptance: the rows whose `device`
  is a device from step 1, or one the person names (the `device` or `license_id` in their
  box's `/etc/teaport/license.json`, or `voxtral --device-id`), and whose `acceptance_id`
  is no longer in `acceptances` (or is empty). A row of that device whose acceptance is on
  record and is someone else's (a box sold on) is that person's, not this one's. Send the
  person a copy of their rows.
- **Erasure requests:** the acceptance, download and license key rows found as above are
  **kept, and used only for the license**. They are not deleted early.
  - **While the license is in force** (a personal key unexpired or renewing, an appliance
    or commercial key, which never expires, or downloads under the acceptance), the rows
    are needed to perform it (Art. 6(1)(b)), so erasure under Art. 17(1) does not reach
    them.
  - **After that,** they are kept to establish or defend legal claims (Art. 17(3)(e)),
    until their own retention above deletes them. A revoked key's row is kept while it
    must stay on the revocation list.
  - **Restricted:** they are used for nothing but the license, read only to answer a
    license question or a legal claim. Note the request, with the rows' ids, in the
    record of privacy requests kept outside this repository, so later reads know.
  - The request changes nothing about the license: the keys keep working and renewing.
  - Everything else the request covers is still deleted: support mail, any copy outside
    D1.
  - `license_makers` (ids and a time) and `link_secret_hash` (a hash) are not personal
    data.
- **Ending the license** is a separate request from erasure:
  - **Downloads:** set `revoked_at` on the person's acceptances. That stops further
    downloads and, for their personal keys, renewal.
  - **Personal keys:** release them (`released_at`). They renew no more, each works until
    it expires plus the engine's grace period, and its device slot is freed.
  - **An appliance:** unlink the owner (`acceptance_id = NULL` on its key). The key stays
    with the box, which it belongs to.
  - The rows themselves stay, kept as above, until their retention ends. The privacy
    notice says this (§7).
