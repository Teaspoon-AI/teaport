# Releasing the brain package

The brain ships as the `teaport-brain` .deb (#60). CI builds it; a person releases it. Nothing
in CI uploads it: the upload to the download bucket and the manifest entry are the two steps
that make a release, and both are deliberate.

What a release is, end to end:

    tag brain-vX.Y.Z  ->  CI builds the .deb  ->  you test it  ->  you upload it
                      ->  manifest PR (url + sha256)  ->  merge publishes the manifest

`install.sh` reads `manifest/stable.json` from get.teaspoon.tech, so a package a box can
install by itself exists only once its manifest entry is merged *and* published. From then
on `teaport update` offers it to every box on the channel whose installed package is older
(it reads the version from the `.deb`'s file name, so keep the name as below), and installs
it with the installer at `brain.repo`/`brain.tag`.

## Before the tag

- [ ] `main` is green, and it is the commit you mean to ship (the tag must be on it).
- [ ] `BASE_VERSION` in `packaging/build-deb.sh` is X.Y.Z. `build-deb.sh` refuses a release
      whose version is not `BASE_VERSION`, because the dev builds of this tree are numbered
      below it (`X.Y.Z~dev<run>+g<sha>`); for any release after the first, bump it in a PR
      first.
- [ ] The license material matches the lock. If `brain/uv.lock` changed since the last
      release (`git diff brain-v<previous>..HEAD -- brain/uv.lock`), read the changes for a
      new package under the LGPL, GPL, AGPL or a license with its own terms, and update
      `THIRD_PARTY_LICENSES.md` and `packaging/deb/copyright`. `teaport licenses` on a box
      with the new package shows every package's license and marks the LGPL ones; "not
      stated" needs a look.
- [ ] The LGPL notice (soxr, libsndfile, num2words) is still true, and the source versions it
      names are the ones in this lock. The written source offer (stefano@teaspoon.tech) runs
      three years from the release that shipped those versions, so each release has its own
      three years: requests for an older release are still answered.

## Cut it

```sh
git tag brain-vX.Y.Z <commit>      # on main, nothing else
git push origin brain-vX.Y.Z
```

CI's `brain-deb` job builds from the tag, on the arm runner, and runs the self-check,
`dpkg -V` and shared-library checks against the installed package. Its artifact is
`teaport-brain-deb` (the `.deb` and its `.sha256`):

```sh
gh run download <run id> -n teaport-brain-deb -D /tmp/brain-release
cd /tmp/brain-release && sha256sum -c teaport-brain_X.Y.Z_arm64.deb.sha256
dpkg-deb -f teaport-brain_X.Y.Z_arm64.deb Package Version Architecture
```

- [ ] The version is exactly `X.Y.Z`, with no `~dev` or `.dirty`, the architecture is `arm64`,
      and the checksum matches.

## Test it on a box that is not the one you live on

- [ ] Copy the .deb into the checkout on the spare box (the bare name is read from where
      you run `install.sh`), then
      `TEAPORT_BRAIN_DEB=teaport-brain_X.Y.Z_arm64.deb ./install.sh --only brain`:
      a first install on a box that still has the old venvs, and an upgrade over the
      previous release. For the first release there is no previous release: install a CI
      dev build the same way (the brain-deb artifact of any run) and upgrade from that. The
      run must end with the brain up.
- [ ] `teaport doctor` has no failures, `dpkg -V teaport-brain` is silent.
- [ ] The Settings page opens; its footer shows the revision and build date; `/licenses`
      opens, and so does `teaport licenses --notices`.
- [ ] A call or a room turn works end to end.
- [ ] `./install.sh --rollback brain` after an upgrade puts the previous package (the dev
      build, for the first release) back, and a second run undoes it.

The first release is the oldest a box can go back to: a box that had the pre-package venvs has
no earlier package to return to, and `install.sh` removes those venvs once the package's brain
is running.

## Upload it

Uploading is outward-facing and cannot be taken back: a version, once served, is never
overwritten (the manifest pins its sha256, and apt treats a second X.Y.Z as the same package).

```sh
aws --profile teaport s3 cp teaport-brain_X.Y.Z_arm64.deb \
  s3://teaport-get/dl/brain/teaport-brain_X.Y.Z_arm64.deb \
  --content-type application/vnd.debian.binary-package
```

- [ ] Do not `curl` the new URL before the upload has finished: the edge caches a 404 for a
      few minutes. Check it with `?x=$RANDOM` appended first, then the plain URL.

## Right after the tag

- [ ] Bump `BASE_VERSION` in `packaging/build-deb.sh` to the next release, in a PR. Until you
      do, main's dev builds are `X.Y.Z~dev…`, which sort *below* the release you just cut: a
      box on the release that is given one has to downgrade to take it.

## The manifest

In a PR, set in `manifest/stable.json` (the beta channel keeps its `TODO` until a beta):

```json
"brain": {
  "repo": "Teaspoon-AI/teaport", "tag": "brain-vX.Y.Z",
  "deb": {
    "url": "https://get.teaspoon.tech/dl/brain/teaport-brain_X.Y.Z_arm64.deb",
    "sha256": "<the .sha256 file's hash>"
  }
}
```

- [ ] `brain.tag` is the release tag, not `main`: `teaport update` runs that tag's
      `install.sh` as root, and refuses a branch (it moves) and any installer without
      `UPDATE_PROTOCOL=1`. The Discord bridge is cloned from the same tag.
- [ ] With `access` in the manifest (the engine license gate), `brain.tag` is a tag cut
      at or after the gate's merge commit. `teaport update` runs that tag's
      `install.sh --only engine` as root, and an installer from before the gate ignores
      `access`: every gated download gets a 401 once the gate enforces, so every engine or
      model update fails and rolls back. `brain-v0.1.0`, `brain-v0.1.1-rc1` and
      `brain-v0.1.1-rc2` all predate it. `manifest/check.py` refuses such a tag: it reads
      the tag's `install.sh`, which must say `ACCESS_PROTOCOL=1` (the gate's installer
      does). It reads the installer rather than comparing commits because a PR may be
      squash-merged, so the gate's merge commit is not known in advance.
- [ ] The PR's `publish` check downloads the package and compares its sha256
      (`manifest/check.py`); it fails when the upload is missing or differs. That is why the
      upload comes first.
- [ ] For a gated file (the engine's files and models), a pull request's `publish` run has
      no `DL_CHECK_TOKEN`. It checks only that the file refuses an anonymous download and
      is not served at an encoded path, not its sha256; the merge's run compares it, but
      only after the merge. So before merging a release PR, run the full check locally,
      with the token read from a prompt, which keeps it out of your shell history:

      ```sh
      read -rsp 'DL_CHECK_TOKEN: ' DL_CHECK_TOKEN && echo && export DL_CHECK_TOKEN
      python3 manifest/check.py manifest/<channel>.json   # beta: add --placeholders-ok
      unset DL_CHECK_TOKEN
      ```

      It downloads every artifact (~4.6 GB), and the gate logs those downloads as `ci`.
- [ ] `brain.deb` is in `REQUIRED` in `manifest/check.py` (since 0.1.0), so a stable
      manifest without one fails the check. The beta channel's `TODO` passes only under
      `--placeholders-ok`.
- [ ] A channel never names an older brain or engine than a box on it may have:
      `teaport update` refuses such a release outright (`update_apply.not_older`), so a
      box that took a beta and is moved to stable gets nothing until stable catches up.
      Engine releases are ordered as `dpkg --compare-versions` orders them: a dev or
      test engine is named with `~` (`1.7~dev1` sorts before `1.7`), never `-` or `+`
      (`1.7-dev` sorts after `1.7`, and would hold a box back from the release).
- [ ] A model change ships with a new `engine.release`. Model sha256s have no order, so
      the engine release is the only thing that tells a newer set of models from an older
      one; a channel that changes `models` under the same engine can take a box's models
      back.
- [ ] The engine's files and models (every URL under the manifest's `access.gated`:
      `dl/engine/`, `dl/models/`) go to the private bucket `teaport-engine-dist`, never
      `teaport-get`. The download gate Worker (`worker/`) serves them only after the
      engine license is accepted; a copy in `teaport-get` would be public. Its
      `THIRD_PARTY_NOTICES.txt` goes to `teaport-get` under `dl/notices/`, public on
      purpose.
- [ ] No gated file is left in `teaport-get`. The Worker is routed on
      `get.teaspoon.tech/dl/engine/*` and `/dl/models/*`, and a percent-encoded path
      (`dl%2Fengine%2F…`, `dl/engine%2F…`) matches neither route, so the public bucket
      answers it: a copy left there is served to anyone, around the gate. The `publish`
      check asks for every gated file that way on every run, and fails on a 2xx.
- [ ] The gate's `GATE` in `worker/wrangler.toml` is `"enforce"`. `"open"` serves a gated
      file to a request without a token (marked `x-teaport-gate: open`): it served the
      switchover, and is the way back below. While it is open, every `publish` run warns,
      and the weekly run fails (`check.py --require-enforce`). The switchover, in order:
      1. Done: the private bucket `teaport-engine-dist` holds the gated files, the D1
         database and the Worker's secrets (`TOKEN_KEY`, `CHECK_TOKEN`, and the repo
         secret `DL_CHECK_TOKEN`) are set, the notices are in `teaport-get` under
         `dl/notices/`, and the Worker was deployed with `GATE = "open"`. An anonymous
         download was served (`curl -sI` on a gated URL: 200, `x-teaport-gate: open`), so
         the installer on main from before the gate still downloaded, through the
         Worker.
      2. Done: `dl/engine/*` and `dl/models/*` are deleted from `teaport-get`, so
         `curl -sI 'https://get.teaspoon.tech/dl%2Fengine%2Fteaport-engine-1.6-pos.bin'`
         answers 404.
      3. Done: the installer that accepts through the Worker is merged (#439), and the
         Worker is redeployed from main's HEAD with `GATE = "open"`. Accept → token → a
         ranged download was checked against it.
      4. Done (#460, Worker version 30ffbbee): `GATE = "enforce"` in
         `worker/wrangler.toml`, deployed from main's HEAD after noting the live, open
         version id (`cd worker && npx wrangler deployments status`). These checks passed,
         and they are the checks after any deploy of the Worker, in this order:
         - Without a token: `curl -sI` on a gated URL answers 401, with no
           `x-teaport-gate` header. This is the check that the gate enforces: the
           two below pass with the gate open too (the publish check only warns).
         - A customer's token: `POST /api/token` with a test acceptance's id, then
           `curl -sI -r 0-0` on a gated file with that token: 206. This takes the path
           every install takes: the D1 lookup of the acceptance and the current license
           read from the manifest. It records no new acceptance, and a HEAD records no
           download (a GET would, against that acceptance: use a test one, not a box's).
         - `CHECK_TOKEN`: run a `publish` check (Actions → publish → Run workflow), which
           fetches every gated file with `DL_CHECK_TOKEN` and compares its sha256. On
           main it also uploads the manifests and the bootstrap again, unchanged.
         If enforcing breaks installs, the way back is a Worker version with the gate open:
         `wrangler rollback <version-id>`, with the locked tool (`(cd .github/wrangler &&
         npm ci)`, then from `worker/` `../.github/wrangler/node_modules/.bin/wrangler
         rollback <version-id>`), to the open version noted before the
         deploy (a bare `rollback` takes the deployment before the current one, which a
         later `wrangler secret put` changes; wrangler asks before rolling back over
         changed secrets), or, with the id lost, a PR to main that sets `GATE = "open"`
         (the workflow deploys it).
         The weekly check fails while it is open. Then fix main and deploy main again.
      5. Done: deleted `dl/engine/teaport-engine-1.6-THIRD_PARTY_NOTICES.txt` from
         `teaport-engine-dist`. It is a switchover-only copy: main's manifest before #439's
         merge named the notices under `dl/engine/`, which the open Worker serves from
         there. The notices' place is `teaport-get` `dl/notices/`; once the gate enforces,
         nothing should read the copy.
- [ ] A change to `worker/`, to the deploy tool (`.github/wrangler/`) or to the workflow
      deploys through the `worker-deploy` workflow once it is on main:
      Actions → worker-deploy, approve the `worker-deploy` environment. The job runs the
      Worker's tests, prints the live version id first (the rollback target), applies D1
      migrations, deploys, and checks that an anonymous gated download answers as
      `GATE` says. After it, run step 4's token and `CHECK_TOKEN` checks. To go back, use
      step 4's way back (`wrangler rollback <version-id>`, the id the job printed, with
      the locked tool: `(cd .github/wrangler && npm ci)`, then from `worker/`
      `../.github/wrangler/node_modules/.bin/wrangler rollback <version-id>`),
      not a deploy by hand. To deploy main again (the first time, or after fixing the
      environment), use Run workflow from main, not Re-run on an older run: a re-run
      deploys that run's commit. A rollback does not undo D1 migrations, which the job applies
      before it deploys: a migration must leave the schema usable by the version before
      it (add, never rename or drop).
- [ ] Merge. The `publish` workflow uploads the manifests and reads each back from
      get.teaspoon.tech.

## GitHub settings

What the release path relies on outside the repo's files (Settings on GitHub). teaport
pushes from one account, `teaspoonai`, so no rule here may need a second person: a PR's
author cannot approve it, and an environment with "Prevent self-review" ticked never
deploys a run its only reviewer started. The same account is the one the coding agents
on the development machine use, so an environment's reviewer is a step a person sees,
not a barrier an agent cannot cross. What protects a box is elsewhere: each file's
sha256 in the manifest (and, with manifest signing, the signature the box verifies), and
the review of what merges to main, which is also what decides what the download gate
lets through.

- **`main`**: ruleset "main: PRs and green CI". No deletion, no force push, a change
  only through a PR with the required checks green: `brain (ubuntu-latest)`,
  `brain (ubuntu-24.04-arm)`, `brain-deb`, `plugin`, `formal`, `installer`, `worker`
  and `docs`. No approvals. The admin role bypasses it only by merging a PR, never by
  pushing.
- **`worker-deploy` environment** (`.github/workflows/worker-deploy.yml`). GitHub creates
  it, unprotected, the first time the workflow names it; set its protections before its
  secret, or the next change to `worker/` deploys unapproved:
  - required reviewer `teaspoonai`, "Prevent self-review" unticked;
  - "Allow administrators to bypass configured protection rules" unticked;
  - deployment branches: `main` only;
  - secret `CLOUDFLARE_API_TOKEN`, an environment secret so no other workflow reads
    it: an API token for this account only, with Workers Scripts: Edit, Workers
    Routes: Edit and Zone: Read (zone `teaspoon.tech`: wrangler looks the zone up by
    name for the routes, after it uploads the script) and D1: Edit, and no User Details or
    Memberships permission (wrangler prints what those can read when a call fails, and
    the job logs are public; the workflow masks email addresses in wrangler's output
    too). The account's name should not be an email address either: Cloudflare's
    default is "<email>'s Account";
  - variable `CLOUDFLARE_ACCOUNT_ID`.
- **`r2-publish` environment** (`.github/workflows/publish.yml`'s upload job): deployment
  branches `main` only, no reviewer; secrets `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` and
  `R2_ENDPOINT`, an R2 token with write access to `teaport-get`, the bucket that serves
  the manifests and the bootstrap a box runs as root. Without the branch policy, a
  workflow on any branch could read them.
- **Repository secret `DL_CHECK_TOKEN`**: equal to the download gate Worker's
  `CHECK_TOKEN`; the publish check downloads the gated files with it on every run but a
  pull request's. Change both together (`wrangler secret put CHECK_TOKEN` with the locked
  wrangler, under "Worker secrets", then the secret), or the next check fails.
- **`.github/CODEOWNERS`** names who answers for the paths that ship to users or serve
  them. No rule requires the owner's review.

## Worker secrets

The download gate Worker's secrets are set on the Worker, from `worker/`, with the locked
wrangler: `../.github/wrangler/node_modules/.bin/wrangler secret put <NAME>`, after `(cd
.github/wrangler && npm ci)` from the repository's root (`wrangler` below means that one).
They are never in `worker/wrangler.toml`, and the `worker-deploy` workflow leaves them
alone. A `secret put` takes effect at once, as a new Worker version, without CI: whoever
runs it is the review.

- **`TOKEN_KEY`** signs every download token. Changing it stops every token issued (a box
  gets a new one on its next run, from its receipt). It also keys the mark of
  `FACTORY_TOKEN` in `maker_acceptances`, so the daily cap counts from zero again.
- **`CHECK_TOKEN`** is the publish check's (the repository secret `DL_CHECK_TOKEN`, under
  GitHub settings).
- **`FACTORY_TOKEN`** is the factory station's (teaport#464), set by the product owner:
  `openssl rand -hex 32` (the Worker records nothing for one shorter than 32 characters,
  or one equal to `CHECK_TOKEN` or `TOKEN_KEY`), put on the Worker, on the station and in
  the password manager, nowhere else (apart from Workers Logs, below). It is never a
  GitHub secret or variable: no workflow needs it, and CI never sees it (the Worker's
  tests use a made-up one). It is never on a box either.
  - **What it does:** when a box provisions itself at its first boot in the factory (it
    asks the station's `/provision` for its serial), the station sends `POST
    /api/factory` with `FACTORY_TOKEN`, the box's `device_id` and the installer revision
    the box will run. The Worker records a maker acceptance for that box
    (`maker_acceptances`: Teaspoon AI installing its own box, no one's acceptance of the
    license) and returns its id, which reaches the box in the `/provision` answer. The
    box writes it as its license receipt (below). Its first-boot `install.sh` gets
    download tokens with it, whatever the license's version, for `MAKER_MAX_DAYS` (3, in
    `worker/wrangler.toml`) after provisioning. The seal removes the receipt, so the box
    ships without one and its owner accepts the license (teaport#465) before its first
    engine download or update.
  - **What a leak exposes:** whoever holds it can record maker acceptances for made-up
    boxes, and each gets every gated file (all of `dl/engine/` and `dl/models/`, the same
    files a customer's token reaches) for `MAKER_MAX_DAYS`, with no license accepted.
    `CHECK_TOKEN` reaches the same files. `FACTORY_TOKEN` itself downloads nothing and
    gets no token.
    Each made-up record also gets an engine license key (`POST /api/license {maker_id,
    device}`, teaport#474): an `appliance` key, for any `tpdev2` that holds no live
    appliance key and no revoked row. That is up to `FACTORY_DAILY_MAX` keys a day, and
    they never expire: each is a free commercial license for that hardware. With a box's
    serial (guessable: docs/engine-license-data.md, "The factory's rows") and its
    `tpdev2`, a made-up record for the same serial can also take that box's key (a key
    moves to a newer record of its own serial), and once a box's old record is gone (past
    `RETENTION_DAYS`), a record for any serial can take its key.
    The station's `/provision` hands out the same records without the secret leaking, to
    whoever can ask it: so it answers only to the boxes' USB network (below). If the
    factory's public IP address is stable, a Cloudflare rule letting `/api/factory` in
    only from it would make a leaked secret close to useless elsewhere (not set up).
  - **What slows a leak down, and what shows it:** at most `FACTORY_DAILY_MAX` (50) boxes
    are recorded in any 24 hours (a box recorded again within the day is not counted
    again, so the cap limits made-up boxes; records for one box are limited to 10 in 24
    hours), and
    20 requests a minute per IP address. That limit is shared: the station's calls and its
    boxes' token requests come from one address through its NAT, so a batch of boxes can
    meet a 429, which their retries ride out. Each record holds its time, box, IP address
    and country, so records from outside the factory's network, or for boxes it never
    built, stand out: `wrangler d1 execute teaport-gate --remote --command "SELECT
    created_at, device_id, ip, country FROM maker_acceptances ORDER BY created_at DESC
    LIMIT 50"`. Neither brake stops one holder: one record downloads everything.
  - **Rotating it:** `wrangler secret put FACTORY_TOKEN` with a new value, then the
    station's copy, and, a minute later (an edge can answer for the old version that
    long), restart `factory serve`, which reads it at startup (stripping the trailing
    newline `openssl rand -hex 32 > file` leaves). That stops new records; boxes already
    provisioned keep theirs. The daily cap counts from zero for the new secret. Rotate it
    when anyone who held it leaves, and on any doubt. Then clean up what the leak made
    (below). A Worker version carries the secrets it was deployed with, so a rollback (`wrangler
    rollback`, the way back above) to a version from before a rotation brings the old
    `FACTORY_TOKEN` back (wrangler asks first): rotate again after it, by redeploying a
    fixed main and then `secret put` (a plain `secret put` is refused while the deployed
    version is not the latest), or with `wrangler versions upload` from the rolled-back
    commit, `wrangler versions secret put FACTORY_TOKEN`, and `wrangler versions deploy
    <the id that last command printed>@100%`. A rollback to a Worker from before the
    factory kind refuses every maker acceptance (and its retention cron leaves them alone)
    until main is deployed again.
  - **Cleaning up after a leak,** in this order. Rotate `FACTORY_TOKEN` first (above), so
    no new record can be made. Then revoke the suspect maker acceptances, before touching
    any key: the Worker refuses every mint, move and renewal under a revoked maker
    acceptance, so that stops whatever the leak could still do with the records it made
    (revoking one changes no license row). Only then sort their keys, revoke the made-up
    ones and give the real ones back. `worker/test/leak-runbook.test.mjs` runs the
    commands below, as written here, against a leak, so change them together.
    - **The placeholders.** `<LEAK_START>` is the earliest time the secret may have been
      out, in the stored form, with milliseconds: `2026-12-01T00:00:00.000Z`. Times are
      compared as text, and `2026-12-01T00:00:00Z` sorts after
      `2026-12-01T00:00:00.400Z`, so a shorter form misses that first second.
      `<FACTORY_IPS>` is every public address the station calls from, IPv4 and IPv6,
      quoted and comma-separated: `'198.51.100.10', '2001:db8::10'`. `<KNOWN_RECORD>` is
      the id of a maker acceptance the station made with the leaked secret (it gives the
      secret's `mark`). `<NOW>` is the time, in the same form as `<LEAK_START>`.
      `wrangler` is the locked one, from `worker/`.
    - **What is a real box's key.** A key under a suspect record is real if it was made
      before `<LEAK_START>`, or it was first issued (`first_maker_id`, which a move never
      changes) under a record that is not suspect: a real box's key that a suspect record
      took, the box built before or during the leak. It is also real if its `device` is
      the `tpdev2` the same serial's box held a key for before the leak (a key bound to
      that box's own hardware is of use on that box only). Anything else is made-up: a key
      first issued under a suspect record, even one moved on to another suspect record,
      and even under a serial Teaspoon AI sold, as a made-up record can name a sold serial
      and get a key for other hardware.
    <!-- leak-runbook:begin -->
    1. **The suspect records,** and a check of `<LEAK_START>`. Compare both lists with the
       station's own provisioning log (the serial and time of each box it provisioned). A
       record in the first list that the station made is not suspect: its address belongs
       in `<FACTORY_IPS>`. The second list is every record the leaked secret made before
       `<LEAK_START>` (by its `mark`), with whether it came from a factory address: if any
       of them is missing from the station's log, the secret was out earlier. Move
       `<LEAK_START>` before it and start again from here; a `<LEAK_START>` set too late
       finds nothing, and the check in step 6 would still print 0.

       ```bash
       wrangler d1 execute teaport-gate --remote --command "SELECT m.id, m.created_at, m.device_id, m.ip, m.country FROM maker_acceptances m
         WHERE m.created_at >= '<LEAK_START>' AND COALESCE(m.ip, '') NOT IN (<FACTORY_IPS>) ORDER BY m.created_at"
       wrangler d1 execute teaport-gate --remote --command "SELECT m.id, m.created_at, m.device_id, m.ip, COALESCE(m.ip, '') IN (<FACTORY_IPS>) AS from_factory
         FROM maker_acceptances m WHERE m.mark = (SELECT k.mark FROM maker_acceptances k WHERE k.id = '<KNOWN_RECORD>')
           AND m.created_at < '<LEAK_START>' ORDER BY m.created_at DESC"
       ```

    2. **Revoke them, first** (a revoked record's box gets no token, and its owner
       accepts):

       ```bash
       wrangler d1 execute teaport-gate --remote --command "UPDATE maker_acceptances SET revoked_at = '<NOW>'
         WHERE created_at >= '<LEAK_START>' AND COALESCE(ip, '') NOT IN (<FACTORY_IPS>) AND revoked_at IS NULL"
       ```

    3. **Their keys, sorted** (`kind` is `real` or `made-up`, by the rule above):

       ```bash
       wrangler d1 execute teaport-gate --remote --command "SELECT l.license_id, l.device, l.created_at AS key_created, l.first_maker_id, l.revoked_at, m.id AS maker_id, m.device_id,
         CASE WHEN (l.created_at < '<LEAK_START>'
           OR l.first_maker_id IS NULL OR l.first_maker_id NOT IN (SELECT f.id FROM maker_acceptances f WHERE f.created_at >= '<LEAK_START>' AND COALESCE(f.ip, '') NOT IN (<FACTORY_IPS>))
           OR EXISTS (SELECT 1 FROM licenses p JOIN maker_acceptances pm ON pm.id = p.maker_id
             WHERE p.device = l.device AND p.tier = 'appliance' AND p.created_at < '<LEAK_START>'
               AND pm.device_id = (SELECT s.device_id FROM maker_acceptances s WHERE s.id = l.maker_id)))
         THEN 'real' ELSE 'made-up' END AS kind
         FROM licenses l JOIN maker_acceptances m ON m.id = l.maker_id
         WHERE m.created_at >= '<LEAK_START>' AND COALESCE(m.ip, '') NOT IN (<FACTORY_IPS>) ORDER BY kind, m.device_id"
       ```

    4. **Revoke the made-up keys.** That stops their renewals and bars their devices from
       any other key. It does not stop the keys themselves: an appliance key never
       expires, and boxes learn of a revocation only from the revocation list
       (`/api/revocations`, teaport#474 W2). Until W2 ships, they keep working, offline and
       on.

       ```bash
       wrangler d1 execute teaport-gate --remote --command "UPDATE licenses SET revoked_at = '<NOW>', revoke_reason = 'FACTORY_TOKEN leak: made-up box'
         WHERE revoked_at IS NULL AND maker_id IN (SELECT m.id FROM maker_acceptances m WHERE m.created_at >= '<LEAK_START>' AND COALESCE(m.ip, '') NOT IN (<FACTORY_IPS>))
           AND NOT (licenses.created_at < '<LEAK_START>'
             OR licenses.first_maker_id IS NULL OR licenses.first_maker_id NOT IN (SELECT f.id FROM maker_acceptances f WHERE f.created_at >= '<LEAK_START>' AND COALESCE(f.ip, '') NOT IN (<FACTORY_IPS>))
             OR EXISTS (SELECT 1 FROM licenses p JOIN maker_acceptances pm ON pm.id = p.maker_id
               WHERE p.device = licenses.device AND p.tier = 'appliance' AND p.created_at < '<LEAK_START>'
                 AND pm.device_id = (SELECT s.device_id FROM maker_acceptances s WHERE s.id = licenses.maker_id)))"
       ```

    5. **Give the real keys back:** each to its box's own newest record that is not
       suspect (the key file does not change: it names no maker record). A box with no
       such record left (past its retention), or whose record holds another key (the
       one-key-per-record index refuses the move), is unlinked instead (`maker_id`
       empty), which keeps its key renewing. Nothing here releases or revokes a real key,
       and both statements take real keys only (the rule above), so a made-up key is
       never given a record, even if step 4 was missed.

       ```bash
       wrangler d1 execute teaport-gate --remote --command "UPDATE OR IGNORE licenses SET maker_id = (SELECT o.id FROM maker_acceptances o
           WHERE o.device_id = (SELECT s.device_id FROM maker_acceptances s WHERE s.id = licenses.maker_id)
             AND NOT (o.created_at >= '<LEAK_START>' AND COALESCE(o.ip, '') NOT IN (<FACTORY_IPS>)) ORDER BY o.created_at DESC LIMIT 1)
         WHERE revoked_at IS NULL AND maker_id IN (SELECT m.id FROM maker_acceptances m WHERE m.created_at >= '<LEAK_START>' AND COALESCE(m.ip, '') NOT IN (<FACTORY_IPS>))
           AND (licenses.created_at < '<LEAK_START>'
             OR licenses.first_maker_id IS NULL OR licenses.first_maker_id NOT IN (SELECT f.id FROM maker_acceptances f WHERE f.created_at >= '<LEAK_START>' AND COALESCE(f.ip, '') NOT IN (<FACTORY_IPS>))
             OR EXISTS (SELECT 1 FROM licenses p JOIN maker_acceptances pm ON pm.id = p.maker_id
               WHERE p.device = licenses.device AND p.tier = 'appliance' AND p.created_at < '<LEAK_START>'
                 AND pm.device_id = (SELECT s.device_id FROM maker_acceptances s WHERE s.id = licenses.maker_id)))"
       wrangler d1 execute teaport-gate --remote --command "UPDATE licenses SET maker_id = NULL
         WHERE revoked_at IS NULL AND maker_id IN (SELECT m.id FROM maker_acceptances m WHERE m.created_at >= '<LEAK_START>' AND COALESCE(m.ip, '') NOT IN (<FACTORY_IPS>))
           AND (licenses.created_at < '<LEAK_START>'
             OR licenses.first_maker_id IS NULL OR licenses.first_maker_id NOT IN (SELECT f.id FROM maker_acceptances f WHERE f.created_at >= '<LEAK_START>' AND COALESCE(f.ip, '') NOT IN (<FACTORY_IPS>))
             OR EXISTS (SELECT 1 FROM licenses p JOIN maker_acceptances pm ON pm.id = p.maker_id
               WHERE p.device = licenses.device AND p.tier = 'appliance' AND p.created_at < '<LEAK_START>'
                 AND pm.device_id = (SELECT s.device_id FROM maker_acceptances s WHERE s.id = licenses.maker_id)))"
       ```

    6. **Check that no live key is left under a suspect record.** It must print 0; if it
       does not, go again from step 2.

       ```bash
       wrangler d1 execute teaport-gate --remote --command "SELECT count(*) AS n FROM licenses l JOIN maker_acceptances m ON m.id = l.maker_id
         WHERE m.created_at >= '<LEAK_START>' AND COALESCE(m.ip, '') NOT IN (<FACTORY_IPS>) AND l.revoked_at IS NULL AND l.released_at IS NULL"
       ```
    <!-- leak-runbook:end -->

  - **Turning it off:** `wrangler secret delete FACTORY_TOKEN`. The factory then records
    nothing until a new one is set and on the station; rotate instead to keep it going.
    Never fall back to an ordinary acceptance in Teaspoon AI's name: it records the
    maker as the box's licensee.
  - It travels in the `Authorization` header of `POST /api/factory`, so Workers Logs may
    keep it for their retention (docs/engine-license-data.md, "Who else sees it"), as
    they may `CHECK_TOKEN`.
  - **What teaport-factory does (not built yet):**
    - **The station** (`handle_provision`), for a box it provisions: `device_id` is
      SHA-256 of `teaport-appliance:` plus the appliance serial it assigns (as in the
      box's `/etc/appliance-id`, without its trailing newline), in lowercase hex: the
      station computes it, and the serial is what it knows (the box has its
      `/etc/machine-id` by then, which its owner's acceptance will hash; whether that
      acceptance sends this id instead is teaport#465's to decide). The Worker cannot
      check how it was made. It calls `POST https://get.teaspoon.tech/api/factory`
      (`Authorization: Bearer <FACTORY_TOKEN>`, `{"device_id", "installer": "git:<pin>"}`,
      the pin the box's own agent reports in its `/provision` request (its baked
      `TEAPORT_PIN`, which the agent is to start sending; the station checks it is hex),
      not the station's own, as an `image_id` does not tell bakes apart; with a User-Agent
      of its own (it fills the record's `user_agent`, and Cloudflare's browser check may
      refuse urllib's default); the URL from its own config, not from a manifest, which
      would let whatever publishes one decide where the secret goes) and puts the returned
      `acceptance_id` at the top level of its `/provision` answer, beside
      `appliance_serial`, not inside `config` with `ProvisionConfig`'s keys
      (`ProvisionConfig.from_payload` refuses a key outside its set, so an agent baked
      before the change would never provision; and teaport-factory's docs/06, which
      describes the answer's shape, is to name the new key, not docs/09 §4, which is
      `config`'s set). So the station needs the internet at provisioning, as the box's
      install does just after. Its call has an overall deadline well under the box's
      10-second request (say 5 s, the call in a thread joined with a timeout; a call that
      succeeds after it leaves a record no box gets, one of that box's 10), as urllib's
      `timeout` bounds each socket step, not the call, and not DNS. When it fails (no
      network, 429 from the per-IP limit or a cap, 401 or 503 for a wrong secret or
      setting), the station answers the box non-200, so the box's own retry loop asks
      again later.
    - **Who may get one:** `/provision` hands out what downloads every gated file, so the
      station takes it only from the boxes' USB interfaces: an nft input rule by
      interface, in a filter input chain in `host-firewall.nft` (`table inet`, so IPv6 is
      covered too; renaming the interfaces away from `usbN` also means updating what names
      them, such as the NetworkManager profile for 192.168.55.100), on `serve`'s
      configured port (`iifname "lo" accept`, then `tcp dport <port> iifname != "tpbox*"
      drop`, with the boxes' interfaces named under that prefix by a udev rule on NVIDIA's
      USB ids, such as `ATTRS{idVendor}=="0955", ATTRS{idProduct}=="7020",
      NAME="tpbox$attr{ifindex}"` (unique while the station runs: `%n` is the kernel
      name's number, `usb0` and `usb1` for every box, so a second box's rename would
      collide and the rule would drop it), so a USB uplink never matches; not a `.link`
      file, whose `Name=` names one interface only, while several boxes are attached at
      once), and `factory serve` refuses to start unless that rule covers its port
      (reading the ruleset needs `sudo nft list ruleset`). Binding to its USB address does
      not do it: Linux takes traffic for any of its addresses on any interface, so a host
      on the factory Wi-Fi can reach 192.168.55.100. Nor does `SO_BINDTODEVICE`: each box
      comes up as an interface of its own, made again whenever the box re-enumerates.
      Today it listens on every interface. (The station keeps no record of what it flashed
      or sealed by module, so "only modules it flashed" cannot be checked yet; if it comes
      to, the station should add it.)
    - **Where the code goes:** the Worker call and the loading of `FACTORY_TOKEN` live in
      the station's code (`station_api.py`), never in `device_provision.py` or anything it
      imports: that module is baked verbatim into every box's image (`agent_fileset`).
    - **Sending the secret safely:** the URL must be `https://` (the station refuses
      anything else at startup), redirects are not followed (an opener whose redirect
      handler refuses), and the header is set with `add_unredirected_header`: urllib
      follows a redirect of a POST and copies its headers, `Authorization` included, to
      whatever host it names.
    - **When the Worker refuses:** after an answer whose `error` is `bad_factory_token` or
      `factory_misconfigured` (a wrong secret or setting) the station stops calling until
      it restarts (so after fixing the Worker's settings, restart it too), and after
      `factory_cap` it waits an hour, answering boxes non-200 meanwhile; any other failure
      (a 5xx from Cloudflare itself, no network) is retried at the box's next ask: each
      box keeps asking every few minutes, and every call shares the per-IP limit with the
      boxes' own token requests.
    - **Retries and provisioning again:** the station records a new maker acceptance on
      every `/provision` it answers, and never hands a stored one back: it cannot tell
      whether a stored one still stands (revoked, or near its end), nor a box retrying
      after a lost answer (it gives up after 10 seconds and asks again) from one an
      operator provisions again. The Worker takes that: the daily cap counts boxes, and
      a box gets up to 10 records in 24 hours. It calls the Worker last: after the unit's
      row is committed (not inside the serial allocation) and after everything else in
      the answer is built and checked, just before the 200, so a station failure after
      the call (a bad config, say) cannot spend a box's 10 records on answers it never
      gets. `factory serve` should check its `StationConfig` once at startup. A 429
      `factory_box_cap` means that box was recorded 10 times in 24 hours: look at why, as
      waiting a day is the only way past it short of a rotation; `factory_cap` is the
      daily cap.
    - **Where it keeps `FACTORY_TOKEN`:** a file of mode 0600, the operator's or root's,
      that `factory serve` reads at startup; never the environment (the station copies the
      operator's environment into the bake and flash commands that write box images),
      `StationConfig`'s config (sent to every box), its event log or its logs. Nor does it
      store or log the maker ids it passes on (each downloads every gated file while it
      stands): a prefix at most.
    - **The box's agent** writes the receipt atomically (a temporary file, fsync, rename,
      fsync of the directory) before it writes `/etc/appliance-id` (which marks the box
      provisioned for good, so a crash between the two must not leave a box without one):
      `/var/lib/teaport/eula-accepted.json`, owned by root, mode 0600, `{"method":
      "factory", "acceptance_id": "maker-…"}` and nothing else, in `/var/lib/teaport`
      (made root:root 0755 if it is not there yet) (no license version, which would read
      as an acceptance of it; no name or email). An answer without an `acceptance_id`, or
      with one not matching `^maker-[A-Za-z0-9_-]{24}$` (with `re.fullmatch`: Python's `$`
      lets a trailing newline through) (a station from before the change, say), is a
      failed attempt: the agent writes nothing, not `/etc/appliance-id` either, and asks
      again. The receipt is never in the shared, baked image.
    - **The first-boot unit** runs an installer revision with this support (the
      `TEAPORT_PIN` bump), no longer sets `TEAPORT_ACCEPT_EULA` (with it set, `install.sh`
      accepts the license instead of using the factory record, and stops on a version
      that names no license), and runs only once the box is provisioned
      (`ConditionPathExists=/etc/appliance-id`), so it never starts without a receipt. Its
      boot start already waits for the provisioning unit, and its timer tries again 15
      minutes after a skipped start. (If the agent is to start it sooner, it must be
      `systemctl start --no-block`: a plain start from inside the provisioning unit, which
      the first-boot unit is ordered after, waits on itself for ever.)
    - **The seal** removes `/var/lib/teaport/eula-accepted.json` and checks it is gone, as
      it checks `setup-done`; no receipt at all passes. It refuses a box whose receipt is
      anything but a factory one
      (`"method": "factory"`): another means someone accepted the license on it at the
      factory, in Teaspoon AI's name (to recover such a box: revoke that acceptance and
      remove the receipt; no receipt passes). It also refuses
      a box whose install has not finished. A box that ships with the receipt would
      download engine updates for its owner, within `MAKER_MAX_DAYS`, with no license
      accepted, recorded under the maker's id.
    - **Provisioning a box again** (its install outlasted `MAKER_MAX_DAYS`, or its record
      was revoked): remove its `/etc/appliance-id` (the provisioning unit runs only
      without it), and it records a new maker acceptance at its next boot. The box keeps
      its engine license key: its first-boot request with the new record moves the live
      appliance key to it (same `license_id`; docs/engine-license-data.md, "License
      keys"), when the new record is for the same serial. A box given another serial, or
      a swapped module, gets 403 `maker_serial` until staff release its old key
      (`released_at`); then the new record gets a new one. The old record, which held
      the key, gets none again (403 `maker_spent`), whatever happens to the key. A box whose key, or any key on it, was revoked gets none until staff
      release that row (`released_at`) before provisioning it again.
  - **After the factory:** the owner's acceptance (teaport#465) writes a receipt
    `install.sh` takes as its own (`version`, `acceptance_id`, `"method": "setup"`:
    `brain/teaport_brain/license_accept.py`), or every engine update would ask again. The
    factory install keeps the license's text in `/var/lib/teaport` (`eula_keep_text`) for
    the setup page, which has no internet. The maker record itself stays in
    `maker_acceptances`, with its age past `MAKER_MAX_DAYS` soon after; nothing needs to
    revoke it.
    - **What teaport-factory's seal is to do (F1, not built yet):** write
      `/var/lib/teaport-owner/license-pending` (root's, 0600, in that 0700 directory, beside
      the login's `pending`): setup is unfinished until it goes. Only while it is there do
      the license helpers act for the run user; the link helper removes it once the owner's
      acceptance is linked to the box's key. A box sealed without it never offers the
      license step. Keep `/etc/teaport/license-link.secret` (root's, 0600) with
      `license.json`.
    - **What install.sh is to write (teaport#474 I1, #475, not built yet; today nothing on
      the box writes either file, and the link helper links nothing until both are there,
      the marker staying):** the answer to the factory's `POST /api/license {maker_id,
      device}` is `{payload, signature, link_secret}`. `{payload, signature}` alone is to go
      to `/etc/teaport/license.json` (the engine's strict parser refuses any other field);
      `link_secret` (43 base64url characters), with a trailing newline at most, to
      `/etc/teaport/license-link.secret`, created root:root 0600 before a byte is written
      (the link helper refuses a file anyone else can read). Only a first issue, or a move
      to a new maker record, answers a secret: a factory first boot whose answer has none
      (someone asked with the maker id first, or the key was issued before
      migrations/0005) is a failed provisioning, to be provisioned again (the move mints a
      new secret, and unlinks the previous owner), never sealed. A renewal answers none, and
      leaves the secret file as it is (every link rotates it, and the link helper writes the new one: I1 must never write it but at the first issue or a move). After writing both on a box that already holds an
      owner's acceptance, I1 is to run `/usr/lib/teaport/license_link.py link` as root (the
      timer does too, every 15 minutes while the marker is there).
- **Re-linking an appliance to its owner** (teaport#465, the owner's decision 2026-11-28):
  an appliance whose linked acceptance is not its owner's (someone accepted the license
  on it first, and it was linked, or only `sudo` can change it now) is fixed by hand.
  A Teaport appliance comes with a Commercial License (EULA v2 §3.2), its appliance key;
  the owner's acceptance is `personal` with no `license_id`, plus `owner_use`; who owns the
  box is recorded only by the authenticated link (the product owner's decision, 2026-11-29).
  **Possession of the box outranks any record**, the sales record included: whoever holds
  the box and its admin login links it, and the license server checks the box's link
  secret, which only root on that box can read, and which every link rotates: a previous
  owner's copy links nothing after the real box's next link. Before it, a copy can link
  first (a contest: "A lost link", below), which the box shows and support recovers.
  - **The primary path, from the box, with no SQL.** The owner signs in with their login
    and runs, on the box (`sudo` asks their password):

    ```bash
    # Read the license, and note its sha256.
    sudo python3 /usr/lib/teaport/license_accept.py text </dev/null \
      | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["text"]); print("sha256:", d["sha256"])' | less
    # Accept it, in place of the acceptance on the box (their own email; personal or business).
    sudo python3 /usr/lib/teaport/license_accept.py accept <<'EOF'
    {"email": "owner@example.com", "owner_use": "personal", "eula_sha256": "<the sha256 above>", "replace": true}
    EOF
    # Link it: the box's secret is the proof.
    sudo python3 /usr/lib/teaport/license_link.py link </dev/null
    ```

    Support needs nothing but to check afterwards, if asked, that the key's
    `acceptance_id` changed (proof A's first query).
  - **A lost link, and the recovery code.** Whoever links first wins: a copy of the box's
    secret, made by someone who had root on it (a previous owner, before a private sale),
    can link it, and rotates the secret away from the box, whose next link gets 403. The
    box says so (`license link lost` on its setup page, in Settings and in `teaport
    status`, and in the journal). Nothing can tell the real box from such a copy, so staff
    decide who the owner is, and give them a one-time recovery code, which the box presents
    in place of its secret: it links once, within 24 hours (a lost answer to that link can be
    asked again until the box confirms its new secret, for at most a day), and the rotation that follows
    gives the box a fresh secret, so the copy then links nothing.
    - **A box that never linked** says `license link failed` instead. The box can't tell
      why, so before anything else, support reads the key's row (`relink_key` below) and
      checks:
      - `has_secret` is 0: the key was issued before link secrets, or the
        factory's first issue lost its answer. Provision the box again, because a move
        mints a secret.
      - `device` isn't the box's `tpdev2` (the owner's `voxtral --device-id`): the
        factory set up the wrong box. Release the key and provision the box again.
      - Both match: the box's secret file was written wrong, or a copy linked first.
        This is the lost-link case above.
    - **Who the owner is (support's judgement, recorded with the request):** the sales
      record (serial to buyer) for a box sold by Teaspoon AI and not sold on; else a proof
      of purchase naming the serial; else the claimant's account of the box (when and from
      whom they bought it, the serial on its label, what its setup showed), weighed against
      any other claimant's. The holder of a copy can claim all of this too: with two
      claimants, a documented purchase wins, and the decision and why go into the request's
      record. When in doubt, release the key instead (`released_at`, "License keys") and
      provision the box again.
    - **On the box,** the verified owner, signed in as their login, runs
      `sudo python3 /usr/lib/teaport/license_link.py link --recovery-code` and types the
      code at its prompt (never on the command line). Then their acceptance, as above.
  - **The statements, run by the product owner, never by an agent:** the recovery code, and
    the fallback link (proof A: the factory's records), only when the box cannot reach the
    license server. The requester's values are untrusted: each is typed at a `read` prompt
    (never on a command line) and checked against a strict pattern, and a value that fails
    ends the step before anything is built; anything that does not fit is done by hand. No
    free-form text reaches SQL: an acceptance is found by email only when the address is a
    plain ASCII one with no quote, else by hand, and then by its id. The statements go to a
    file written by `printf` with the values as arguments (a fixed format): a write runs
    with `--file`, a SELECT with `--command` given that file's text as one argument. Paste these functions into a bash shell (nothing runs until one is called),
    then call them in order (worker/test/relink-runbook.test.mjs runs them as written, against
    a stub of wrangler that answers as wrangler 4.166 does: the query API's rows for a
    `--command`, the import API's summary for a `--file`):

    <!-- relink-runbook:begin -->
    ```bash
    relink_values() {   # the box: its license id and serial, and the current license
      read -r -p 'license id: ' lid || return 1
      [[ "$lid" =~ ^[A-Z0-9][A-Z0-9-]{3,39}$ ]] || { echo 'not a license id: stop' >&2; return 1; }
      read -r -p 'serial: ' serial || return 1
      [[ "$serial" =~ ^[A-Za-z0-9-]{1,64}$ ]] || { echo 'not a serial: stop' >&2; return 1; }
      serial_hash="$(printf 'teaport-appliance:%s' "$serial" | sha256sum | cut -d' ' -f1)"
      curl -fsS https://get.teaspoon.tech/manifest/stable.json > manifest.json || return 1
      ver="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["engine"]["eula"]["version"])' manifest.json)" || return 1
      sha="$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1]))["engine"]["eula"]["sha256"])' manifest.json)" || return 1
      [[ "$ver" =~ ^[A-Za-z0-9._-]{1,32}$ && "$sha" =~ ^[0-9a-f]{64}$ ]] || { echo 'bad manifest: stop' >&2; return 1; }
    }
    relink_rows() {   # $1: a SELECT's file, through D1's query API (--command): how many rows it finds
      local out
      out="$(wrangler d1 execute teaport-gate --remote --json --command "$(cat "$1")")" || return 1
      printf '%s' "$out" | python3 -I -c 'import json,sys; print(sum(len(r.get("results") or []) for r in json.load(sys.stdin) if isinstance(r, dict)))'
    }
    relink_one() {   # $1: a SELECT's file: stop unless it finds exactly one row
      local n
      n="$(relink_rows "$1")" || return 1
      [[ "$n" == 1 ]] || { echo "$1 found $n rows, not 1: stop" >&2; return 1; }
    }
    relink_write() {   # $1: a statement's file, through D1's import API (--file), whose answer is
      # a summary, not the rows it changed: the SELECTs before and after it say what it did
      wrangler d1 execute teaport-gate --remote --json --file "$1" > /dev/null
    }
    relink_maker() {   # the key is that serial's: its maker acceptance, or its first
      printf "(maker_id IN (SELECT id FROM maker_acceptances WHERE device_id = '%s') OR first_maker_id IN (SELECT id FROM maker_acceptances WHERE device_id = '%s'))" "$serial_hash" "$serial_hash"
    }
    relink_key() {   # 1. the box's key, a live appliance key of that serial (nothing prints for another box's)
      relink_values || return 1
      printf "SELECT license_id, device, acceptance_id, link_recovery_expires, link_secret_hash IS NOT NULL AS has_secret FROM licenses WHERE license_id = '%s' AND tier = 'appliance' AND revoked_at IS NULL AND released_at IS NULL AND %s;\n" "$lid" "$(relink_maker)" > key.sql
      wrangler d1 execute teaport-gate --remote --command "$(cat key.sql)"
    }
    relink_find() {   # 2. the owner's acceptances, by a plain email only
      relink_values || return 1
      read -r -p 'email: ' email || return 1
      [[ "$email" =~ ^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}$ ]] \
        || { echo 'not a plain address: find the acceptance by hand, then use its id' >&2; return 1; }
      printf "SELECT id, created_at, eula_version, owner_use FROM acceptances WHERE lower(email) = lower('%s') AND device_id = '%s' AND revoked_at IS NULL AND eula_version = '%s' AND eula_sha256 = '%s' ORDER BY created_at DESC;\n" "$email" "$serial_hash" "$ver" "$sha" > acc.sql
      wrangler d1 execute teaport-gate --remote --command "$(cat acc.sql)"
    }
    relink_link() {   # 3. the fallback link: the acceptance on the key, checked in the statement itself
      relink_values || return 1
      read -r -p 'acceptance id: ' aid || return 1
      [[ "$aid" =~ ^[A-Za-z0-9_-]{8,64}$ && ! "$aid" =~ ^maker- ]] || { echo 'not an acceptance id: stop' >&2; return 1; }
      local where
      where="$(printf "license_id = '%s' AND tier = 'appliance' AND revoked_at IS NULL AND released_at IS NULL AND %s AND EXISTS (SELECT 1 FROM acceptances a WHERE a.id = '%s' AND a.revoked_at IS NULL AND a.eula_version = '%s' AND a.eula_sha256 = '%s')" "$lid" "$(relink_maker)" "$aid" "$ver" "$sha")"
      printf 'SELECT license_id FROM licenses WHERE %s;\n' "$where" > link-before.sql
      relink_one link-before.sql || return 1
      printf "UPDATE licenses SET acceptance_id = '%s' WHERE %s;\n" "$aid" "$where" > link.sql
      relink_write link.sql || return 1
      printf "SELECT license_id FROM licenses WHERE license_id = '%s' AND acceptance_id = '%s';\n" "$lid" "$aid" > link-after.sql
      relink_one link-after.sql
    }
    relink_unlink() {   # none of the owner's acceptances on record: unlink, and send the box through setup again
      relink_values || return 1
      printf "SELECT license_id FROM licenses WHERE license_id = '%s' AND tier = 'appliance' AND %s;\n" "$lid" "$(relink_maker)" > unlink-before.sql
      relink_one unlink-before.sql || return 1
      printf "UPDATE licenses SET acceptance_id = NULL WHERE license_id = '%s' AND tier = 'appliance' AND %s;\n" "$lid" "$(relink_maker)" > unlink.sql
      relink_write unlink.sql || return 1
      printf "SELECT license_id FROM licenses WHERE license_id = '%s' AND acceptance_id IS NULL;\n" "$lid" > unlink-after.sql
      relink_one unlink-after.sql
    }
    relink_recovery() {   # a one-time recovery code for the verified owner, for 24 hours
      relink_values || return 1   # the box's values again, fresh: never what an earlier step left
      local code code_hash
      python3 -I -c 'import base64,hashlib,secrets; r=secrets.token_bytes(32); print(base64.urlsafe_b64encode(r).decode().rstrip("=")); print(hashlib.sha256(r).hexdigest())' > code.txt || return 1
      { read -r code; read -r code_hash; } < code.txt
      shred -u code.txt 2>/dev/null || rm -f code.txt
      [[ "$code" =~ ^[A-Za-z0-9_-]{43}$ && "$code_hash" =~ ^[0-9a-f]{64}$ ]] || { echo 'no code: stop' >&2; return 1; }
      printf "SELECT license_id FROM licenses WHERE license_id = '%s' AND tier = 'appliance' AND revoked_at IS NULL AND released_at IS NULL AND %s;\n" "$lid" "$(relink_maker)" > recovery-before.sql
      relink_one recovery-before.sql || return 1
      # The end, by the database's own clock: no shell date, nothing to parse wrong.
      printf "UPDATE licenses SET link_secret_hash = '%s', link_secret_prev_hash = NULL, link_secret_prev_expires = NULL, link_recovery_expires = strftime('%%Y-%%m-%%dT%%H:%%M:%%SZ', 'now', '+24 hours') WHERE license_id = '%s' AND tier = 'appliance' AND revoked_at IS NULL AND released_at IS NULL AND %s;\n" "$code_hash" "$lid" "$(relink_maker)" > recovery.sql
      relink_write recovery.sql || return 1
      # The code only once the key holds it: its hash, an end, and no handover left.
      printf "SELECT license_id FROM licenses WHERE license_id = '%s' AND link_secret_hash = '%s' AND link_recovery_expires IS NOT NULL AND link_secret_prev_hash IS NULL AND link_secret_prev_expires IS NULL;\n" "$lid" "$code_hash" > recovery-after.sql
      relink_one recovery-after.sql || return 1
      echo "give the verified owner this code, by a channel of theirs, never in the request's thread: $code"
    }
    ```
    <!-- relink-runbook:end -->

    For the fallback link, `relink_key`, `relink_find` and `relink_link`; for a lost link,
    `relink_key` then `relink_recovery` (each step reads the box's values again, fresh). Every write
    is checked by SELECTs through D1's query API: one before it must find exactly the row
    it is for, one after it must find that row holding what it wrote (wrangler's answer to a
    `--file` run is the import API's summary, with no rows changed in it), and the code is
    shown only then. A box whose maker acceptances are gone (retention)
    has none of these: it is linked from the box, once it can reach the license server, or
    released and provisioned again.
- **`LICENSE_SIGNING_KEY`** is the online license key, `prod-online-2026-12`
  (teaport#474): `POST /api/license` signs the engine's personal and appliance license
  keys with it (an SSH signature, namespace `teaport-license`). Commercial keys are never
  signed with it: the offline license key signs those. It has to be in Cloudflare, so
  the product owner makes it, and keeps the only other copy in the owner's password
  manager. Where and how the
  keys are kept is in the signing runbook in the private `Teaspoon-AI/teaport-factory`
  repository, `signing/`. Never in git, R2, a GitHub secret or variable, or a box; the
  Worker's tests make throwaway keys of their own.
  - **Making it**, and its OpenSSH public line (`ssh-keygen -y` cannot read openssl's
    PKCS#8 file, so the line is built from the raw key: the `printf` is the key blob's
    header, the string `ssh-ed25519` and the length 32, and the raw key is the last 32
    bytes of the DER public key; bash and zsh both):

    ```bash
    umask 077
    openssl genpkey -algorithm ed25519 -out license-online.pem
    { printf '\000\000\000\013ssh-ed25519\000\000\000\040'
      openssl pkey -in license-online.pem -pubout -outform DER | tail -c 32
    } | base64 -w0 | sed 's/^/ssh-ed25519 /; s/$/ prod-online-2026-12\n/' > license-online.pub
    ssh-keygen -l -f license-online.pub     # 256 SHA256:… prod-online-2026-12 (ED25519)
    ```

    Keep `license-online.pem` (the whole file) and the line in `license-online.pub` in
    the owner's password manager.
  - **Putting it on the Worker:** `wrangler secret put LICENSE_SIGNING_KEY <
    license-online.pem`. The public line goes, by pull request, into `LICENSE_PUBKEY` in
    `worker/wrangler.toml` (deployed by `worker-deploy`; its label must equal
    `LICENSE_KID`) and into the engine's `engine/license_keys/prod.pub` as that line
    followed by its capabilities, comma-separated with no spaces
    (`ssh-ed25519 AAAA… prod-online-2026-12 personal,appliance,revocations`; the engine's
    `docs/LICENSE_KEYS.md`, "Trusted keys"). Until the secret and `LICENSE_PUBKEY`
    are both there and are one key pair, `/api/license` answers 503
    `license_unavailable` and records nothing, so either may come first. Then, once the
    kept copy is checked to open: `shred -u license-online.pem`. The `.pub` file is
    public.
  - **What a leak exposes:** whoever holds it can sign personal and appliance keys for any
    device, for every engine release that trusts `prod-online-2026-12`; not commercial
    ones (the engine's key list gives it no such capability). Every key the Worker signed
    is a `licenses` row, so a key with no row was not. The key never travels in a request,
    so Workers Logs never hold it.
  - **Rotating it** (on a leak, or by plan): make the next key the same way under a new
    label (`prod-online-<year>-<month>`); ship an engine release that trusts both; then, in
    one go, `wrangler secret put LICENSE_SIGNING_KEY` with the new key and a deploy of
    `LICENSE_KID` and `LICENSE_PUBKEY` set to it (`/api/license` answers 503 between the
    two). Every key is signed again under the new one at its next renewal, appliance keys
    included (the daily timer, teaport#474 I2). Drop the old public key from engine
    releases 13 months later, when every personal key has renewed. After a leak, revoking
    what it signed is by dropping the old key from releases; the revocation list
    (`/api/revocations`, W2) only lists keys by id.
  - **A new engine license version** (the manifest's `engine.eula`): from then on every
    personal key's renewal answers 409 `eula_changed` until its owner accepts the new
    version, and nothing is written. The box keeps its key until it expires, plus the
    engine's 30-day grace (teaport#474 E2); teaport asks for the license to be accepted
    again (I2), and that acceptance renews the same key. Appliance keys renew as before.
  - **Rollbacks:** a Worker version carries the secrets it was deployed with, as with
    `FACTORY_TOKEN` above: a rollback past a rotation signs with the old key again (under
    the old `LICENSE_KID`, which the vars of that version carry too). A rollback to a
    Worker from before `/api/license` answers it 404 `not_found`, and the `licenses` table
    stays (migration 0004 only adds).

## Release candidates

A candidate is the next release, tested on spare boxes and the beta channel before
it gets its final number. Tag `brain-vX.Y.Z-rcN` (N from 1, no leading zero) on main,
where X.Y.Z is `BASE_VERSION`. CI builds version **`X.Y.Z~rcN`**:
`teaport-brain_X.Y.Z~rcN_arm64.deb`.

```sh
git tag brain-vX.Y.Z-rcN <commit>   # on main
git push origin brain-vX.Y.Z-rcN
TEAPORT_DEB_PRINT_VERSION=1 TEAPORT_DEB_VERSION=X.Y.Z-rcN packaging/build-deb.sh  # at the tag: prints X.Y.Z~rcN
```

- Debian's `~` sorts before anything, so the order is
  dev builds (`X.Y.Z~devM+g…`) < `X.Y.Z~rc1` < `X.Y.Z~rc2` < `X.Y.Z`. Each candidate,
  and then the release, installs over the one before it as an upgrade, and
  `teaport update` and `update_apply.not_older` order them the same way.
- `BASE_VERSION` stays X.Y.Z through the candidates. Bump it only after the final
  `brain-vX.Y.Z` tag.
- Test a candidate the same way as a release (above). A candidate goes on the
  **beta** channel only: `manifest/beta.json` gets its `brain` entry, with `tag` set to
  the candidate's tag. Stable never names a candidate.
- Upload it under its own name, as above. Like a release, a candidate's file is never
  overwritten: a fix is the next candidate.

## After

- [ ] From a box, with no `TEAPORT_BRAIN_DEB`: `./install.sh --only brain --dry-run` prints
      the download of the package (its URL carries the version), then the real run installs
      it.
- [ ] Note the release (version, sha256, date) where you keep release notes.
