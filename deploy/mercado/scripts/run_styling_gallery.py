"""Feed this file to Odoo 19 shell on the production replica with cron threads off.

A dedicated launchd timer polls once a minute. Odoo owns the five-minute
interval, due check, row lock, failure tracking and next scheduled run.
"""


def run(env):
    job = env.ref('meli_optimization.cron_styling_gallery')
    if not job.active:
        return
    if (job.model_id.model != 'meli.optimization.styling.evidence'
            or job.code.strip() != 'model._cron_styling_backfill()'):
        raise RuntimeError('Unexpected gallery job')
    cron = env['ir.cron']
    with env.registry.cursor() as cr:
        cr.execute("""
            SELECT current_database(), current_setting('mercado.deployment', true),
                   EXISTS (SELECT 1 FROM ir_module_module WHERE state LIKE 'to %')
        """)
        database, deployment, upgrading = cr.fetchone()
        if (database, deployment) != ('mercado', 'production'):
            raise RuntimeError('Unexpected gallery database')
        if upgrading:
            return
        cron._check_version(cr)
        cron._process_jobs_loop(cr, job_ids=[job.id])


if 'env' in globals():
    run(env)
