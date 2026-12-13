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
Public evidence is limited to gallery references with trusted platform origins,
marketplace snapshots and published products, excluding identified screenshot digests.
Private objects are uploaded with explicit private ACL and checked anonymously.
Do not change bucket or object policies to allow anonymous reads of private prefixes.

Deploy the controller and workbench changes together after the probe and reload Odoo.
To stop replication use launchctl bootout gui/$(id -u)/local.odoo.cos-sync.
For rollback restore the previous workbench.js and controller import and reload Odoo.
This does not revoke public URLs. Revoke public read on COS separately if required.
No removal of PostgreSQL originals or COS objects is included.
