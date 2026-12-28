# Mercado COS replica

Use the live Mac checkout. The PostgreSQL original remains authoritative for workers,
publishing, private images and browser fallback. This worker never clears data.
The script targets only company 1 in local mercado on 5433 and the named Guangzhou bucket.
Use a scoped CAM identity in ~/.config/yingshi-odoo/cos.env (mode 600, raw unquoted
COS_BUCKET, COS_REGION, COS_SECRET_ID, COS_SECRET_KEY and optional COS_SESSION_TOKEN).
It needs HEAD/GET and PUT including private ACL. Never grant public write.

    uv venv --python .venv/bin/python .local/cos-venv
    uv pip install --python .local/cos-venv/bin/python -r deploy/mercado/scripts/cos/requirements.txt
    P=.local/cos-venv/bin/python
    D=deploy/mercado/scripts/cos
    "$P" "$D/test_sync.py"
    "$P" "$D/sync.py" inventory
    "$P" "$D/sync.py" check
    "$P" "$D/sync.py" probe

The probe writes two synthetic images to staging/migration-test, checks private 403
and public bytes, and loads the public image via img in headless Chrome.
Stop if any check fails. Review the classification and database backup first.

    "$P" "$D/sync.py" sync --limit 10
    "$P" "$D/sync.py" sync --limit 90
    "$P" "$D/sync.py" sync --limit 400
    "$P" "$D/sync.py" sync
    "$P" "$D/sync.py" sync
    "$P" "$D/install_agent.py"

Limits count pending records. A restart skips verified links. The agent retries up to
50 pending rows every five minutes while logged in. Inspect ~/Library/Logs/local.odoo.cos-sync.
The public image policy is in inventory.sql. It checks company, case and artifact
identity for each reference. It accepts active bestseller images from approved hosts
and their verified library copies, current company garment originals and thumbnails
(including accepted manual uploads), product snapshot source images, successful
image.generate outputs and published listing images. Screenshot digests are excluded.
Collection intake snapshots, failed and pending uploads, arbitrary same-digest copies
and other unmatched artifacts stay private unless independently approved. The policy
does not change snapshot JSON, videos, business documents or ir.attachment access.

For an existing primary deployment, preview counts using sync.py inventory. Run
batch.py --limit 10 --jobs 2 after approval to check a small batch, then batch.py
--jobs 4 for the remaining links. Both primary agents read inventory.sql at runtime.
Deploying this SQL in their live checkout enables automatic reconciliation even
without an Odoo restart. Run audit.py and compare the inventory with the links.
Check anonymous access to an original, preview, thumbnail and private control.
Keep private originals under private/. Public copies have independent object keys.
Changing a link or archiving a record cannot revoke an existing public URL or
cached copy. Review other approved references before revoking an object in COS.

The workbench receives validated COS URLs in a separate media map scoped to the
authorized page or detail. Incomplete links use the authenticated media endpoint.
Direct load failures fall back to Odoo's authenticated image handler.
Private objects are uploaded with explicit private ACL and checked anonymously.
Do not change bucket or object policies to allow anonymous reads of private prefixes.

Deploy the controller and workbench changes together after the probe and reload Odoo.
To stop replication use launchctl bootout gui/$(id -u)/local.odoo.cos-sync.
For rollback restore the previous workbench.js and controller import and reload Odoo.
This does not revoke public URLs. Revoke public read on COS separately if required.
No removal of PostgreSQL originals or COS objects is included.

## COS primary on the Mac

The original instructions above are for initial backfill only. For primary storage use
the live .local/cos-venv interpreter, schema.sql (including mercado_cos_queue),
deploy/mercado/addons/meli_optimization/domain/media_store.py and install_primary.py.
Do not reinstall the old sync agent. The same local PostgreSQL target checks apply.
No new image bytes are persisted in PostgreSQL under cos_direct for company 1 JPEG,
PNG or WebP. The normal artifact.data API still returns Base64. Other companies,
non-image artifacts and standard Odoo attachments keep their existing behavior.

.local/image-storage/mercado.mode accepts dual, cos_direct, cos_only, database.
Use dual while validating or rolling back writes. cos_direct allows the verified
historical database fallback. cos_only turns off that fallback. Do not select
database until all bytea copies have been restored. Switch by atomic rename.

On commit, a PostgreSQL NOTIFY wakes the supervised uploader. Raw bytes are staged
with random file names, fsync and mode 0600. The queue row is committed with the
artifact. A ten-second poll also recovers lost wakeups. Staged bytes stay readable
by authorized workflows while waiting. Publishing requires the verified link.
The existing five-minute agent handles classification changes and missed links.
On rollback, unmatched staging files can be retained. Review them against live
queue tokens and in-flight transactions before any manual cleanup.
Never prune pending/ or backup/ with cache eviction.

    P=.local/cos-venv/bin/python
    D=deploy/mercado/scripts/cos
    "$P" "$D/test_sync.py"
    "$P" "$D/test_primary.py"
    "$P" "$D/audit.py"
    "$P" "$D/audit.py" --remote

Audit manifests and logs live under .local/image-storage. The daily audit checks
backup digests and repairs missing backups. Sunday verification additionally
downloads each independent original and checks its digest. These downloads
consume COS traffic. The local backup shares a physical disk with the Mac DB.
Off-device disaster recovery should be maintained separately.

To roll back, pause producers, set mode dual, run restore_originals.py without
arguments first, then with --apply to rehydrate only missing original bytes.
Verify no NULL image data and no pending tasks before reverting application code.
Never use a pre-migration database dump in place of recent business transactions.
