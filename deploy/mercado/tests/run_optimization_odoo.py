"""Fresh owned cluster only; never reads the developer Odoo configuration."""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import tarfile
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
PG = pathlib.Path('/opt/homebrew/opt/postgresql@16/bin')


def legacy_rows(env):
    from odoo.tools import SQL
    env.flush_all()
    rows = {}
    for model in ('artifact', 'proposal', 'confirmation', 'image.publication', 'library',
                  'garment', 'garment.version', 'garment.line'):
        table = env['meli.optimization.' + model]._table
        env.cr.execute(SQL("SELECT to_jsonb(r) FROM %s r ORDER BY id", SQL.identifier(table)))
        rows[model] = [row for row, in env.cr.fetchall()]
        if not rows[model]:
            raise AssertionError(f'Missing legacy fixture for {model}')
    # This column is added by patrol. Old confirmations must remain active.
    if any(row.pop('patrol_retired', None) for row in rows['confirmation']):
        raise AssertionError('Manual confirmation retired')
    return rows


def seed_legacy(env):
    import base64
    import hashlib
    import io
    from uuid import uuid4
    from PIL import Image
    from odoo.addons.meli_optimization.models.optimization import PREFIX, bounded
    from odoo.addons.meli_optimization.models.variant_workbench import _VARIANT_SNAPSHOT_GUARD

    if PREFIX + 'patrol.run' in env:
        raise AssertionError('Expected a pre-patrol baseline')
    ui = env[PREFIX + 'case']
    admin = env.ref('base.user_admin')
    admin.write({'group_ids': [(4, env.ref(group).id) for group in (
        'meli_optimization.group_editor', 'meli_bff.group_reader', 'meli_oerp.group_mercadolibre_manager')]})
    shop = env['meli.independent.store'].create(dict(name='Fixture', state='connected', seller_id='481',
        marketplace_seller_id='482', site='MLM', logistic_type='fulfillment', access_token='synthetic'))

    def png(case, n, size=24):
        stream = io.BytesIO()
        Image.new('RGB', (size, size), n).save(stream, 'PNG')
        raw = stream.getvalue()
        return env[PREFIX + 'artifact'].create(dict(case_id=case.id, mime_type='image/png',
            data=base64.b64encode(raw), digest=hashlib.sha256(raw).hexdigest()))

    # Use the old manual API to clone the target, freeze the plan and queue its image task.
    batch = env[PREFIX + 'batch'].create(dict(name='Manual'))
    case = ui.create(dict(name='Blue', batch_id=batch.id, shop_id=shop.id))
    identity = dict(company_id=shop.company_id.id, shop_id=shop.id, item_id='MLM123', members=[])
    case._set(dict(variant_identity=bounded(identity), variant_item_id='MLM123', variant_members=[]))
    source = png(case, 1)
    scope = dict(model='traditional', parent_id='CBT456', variant_ids=[], site_variant_ids=[],
                 picture_ids=['blue'], label='Blue', sizes=[])
    payload = dict(shop_id=shop.id, site_id='MLM', title='Dress', item_id='MLM123', variant_scope=scope,
                   source_image_artifact_ids=[str(source.id)])
    env[PREFIX + 'snapshot'].with_context(_variant_snapshot_guard=_VARIANT_SNAPSHOT_GUARD).create(
        dict(case_id=case.id, payload=payload))
    gallery = ui.create(dict(name='Gallery', batch_id=batch.id, collection=True))
    snap = env[PREFIX + 'snapshot'].create(dict(case_id=gallery.id, payload={'title': 'Gallery'}))
    target = png(gallery, 2)
    payload = dict(research_candidate=dict(platform='temu', item_id='81001', visual_category='dress'),
                   images=[dict(artifact_id=str(target.id), sha256=target.digest,
                                mime_type='image/png', width=24, height=24)])
    library = env[PREFIX + 'library']._append(dict(case_id=gallery.id, company_id=env.company.id,
        snapshot_id=snap.id, payload=payload, result_hash=bounded(payload), name='Gallery', site_id='MLM'))
    plan = ui.workbench_library_generate(case.id, library.id, [0], [], case.revision)
    task = env[PREFIX + 'task'].browse(plan['task_ids'])
    image = png(case, 3)
    result = dict(schema_version='1', request_id='fixture',
                  evidence=[dict(id='e', source='fixture', observed_at='2026-11-15T00:00:00Z')],
                  image=dict(image_id='generated', order=0, role='front', artifact_id=str(image.id),
                             source='fixture', evidence_ids=['e'], mime_type='image/png',
                             width=24, height=24, sha256=image.digest),
                  visual_qc=dict(status='passed', candidate_sha256=image.digest, report=dict(decision='accept')))
    claim = task.claim(['image.generate'])
    task.complete(claim['lease_token'], claim['lease_epoch'], 'fixture', result)
    proposal = ui.workbench_image_plan_propose(case.id, plan['generation_plan_id'], task.ids)
    ui.workbench_confirm(case.id, proposal['id'], proposal['digest'])
    preview = dict(target=dict(item_id='MLM123', parent_id='CBT456'), desired_value=[result['image']])
    env[PREFIX + 'image.publication']._append(dict(company_id=env.company.id, case_id=case.id,
        proposal_id=proposal['id'], actor_id=env.uid, preview_digest=bounded(preview), preview=preview,
        state='queued', progress=dict(phase='ready')))

    job_id = ui.workbench_detail_link_submit('https://us.shein.com/Test-p-419690883.html?color_id=7', str(uuid4()))
    job = env[PREFIX + 'detail.link'].browse(job_id)
    original, thumb = png(job.case_id, 4), png(job.case_id, 4, 12)
    identity = dict(platform='mercado-libre-mx', item_key='MLM123', color_key='id:7', color_name='Blue')
    ui._garment_apply(identity, 'collect', [dict(artifact_id=original.id, digest=original.digest,
        thumb_id=thumb.id, thumb_digest=thumb.digest)], admin.id, job_id=job.id)
    return dict(shop=shop.id, plan=plan['generation_plan_id'], tasks=task.ids, target=target.digest,
                original=original.id, rows=legacy_rows(env))


def check_upgrade(env, expected):
    from uuid import uuid4
    from odoo.addons.meli_optimization.models.optimization import PREFIX
    ui = env[PREFIX + 'case'].with_user(env.ref('base.user_admin'))
    if legacy_rows(env) != expected['rows']:
        raise AssertionError('Legacy rows changed during upgrade')
    if not env[PREFIX + 'confirmation'].search([]).is_valid():
        raise AssertionError('Invalid manual confirmation after upgrade')
    if any(ui._store_feature(name) for name in ('patrol_enabled', 'patrol_publish_enabled')):
        raise AssertionError('Patrol enabled by upgrade')
    if env[PREFIX + 'garment.binding'].search_count([]):
        raise AssertionError('Spurious binding created')
    shop = env['meli.independent.store'].browse(expected['shop'])
    run = ui.workbench_patrol_preview(dict(shop_id=shop.id, name='Check'), str(uuid4()))
    target = dict(company_id=env.company.id, shop_id=shop.id, item_id='MLM123', parent_id='CBT456',
                  variant_key='default', signature='default', members=[], site_members=[], site=shop.site,
                  seller_id=shop.seller_id, color='Blue', label='Blue', picture_ids=['blue'])
    line = env[PREFIX + 'patrol.line']._append(dict(run_id=run['run_id'], item_id='MLM123', parent_id='CBT456',
        variant_key='default', signature='default', members=[], site_members=[], decision=dict(target=target)))
    ref = ui._patrol_reference(line, preview=True)
    if ref['kind'] != 'same_source' or ref['artifact_ids'] != [expected['original']]:
        raise AssertionError(ref)
    usage = env[PREFIX + 'patrol.usage']
    counts = [usage.search_count([])]
    for _ in range(2):
        page = ui._patrol_backfill(0)
        if not page['done'] or page['unresolved']:
            raise AssertionError(page)
        env.cr.commit()
        counts.append(usage.search_count([]))
    row, = usage.search([])
    if (counts != [0, 1, 1] or row.plan_id.id != expected['plan'] or row.task_ids != expected['tasks']
            or row.digests != [expected['target']] or row.origin != 'library'):
        raise AssertionError(f'Incorrect backfill {counts}')
    if legacy_rows(env) != expected['rows']:
        raise AssertionError('Backfill changed legacy rows')
    print('Patrol upgrade OK', {name: len(rows) for name, rows in expected['rows'].items()},
          'switches=off bindings=0 reference=same_source usage=', counts, flush=True)


def upgrade_phase(env, directory, addons, seed):
    from odoo.addons import meli_optimization
    if (env.cr.dbname != 'odoo_opt_test' or
            pathlib.Path(meli_optimization.__file__).resolve().parent != pathlib.Path(addons).resolve() / 'meli_optimization'):
        raise AssertionError('Unexpected test environment or addon source')
    fixture = pathlib.Path(directory) / 'legacy.json'
    if seed:
        fixture.write_text(json.dumps(seed_legacy(env)))
        env.cr.commit()
    else:
        check_upgrade(env, json.loads(fixture.read_text()))


def run_upgrade(path, env, command, options, ref):
    commit = subprocess.check_output(['git', 'rev-parse', '--verify', '--end-of-options', ref + '^{commit}'],
                                     cwd=ROOT, env=env, text=True).strip()
    print('Patrol upgrade baseline', commit, flush=True)
    archive = path / 'addons.tar'
    subtree = 'deploy/mercado/addons'
    subprocess.run(['git', 'archive', '--format=tar', '--output=' + str(archive), commit, '--', subtree],
                   cwd=ROOT, env=env, check=True)
    with tarfile.open(archive) as tree:
        tree.extractall(path / 'baseline', filter='data')
    for seed, root in [(True, path / 'baseline'), (False, ROOT)]:
        addons = root / subtree
        opts = [*options, addon_paths(addons), '--no-http']
        action = '--init=' if seed else '--update='
        subprocess.run([*command, *opts, action + 'meli_optimization', '--stop-after-init'],
                       cwd=ROOT, env=env, check=True)
        script = (f"import runpy\nrunpy.run_path({str(pathlib.Path(__file__).resolve())!r})"
                  f"['upgrade_phase'](env, {str(path)!r}, {str(addons)!r}, {seed!r})\n")
        subprocess.run([*command, 'shell', *opts], input=script, text=True, cwd=ROOT, env=env, check=True)
    return 0


def addon_paths(addons):
    return '--addons-path=' + ','.join(map(str, (ROOT / 'addons', addons, ROOT / '.local/addons')))


def main():
    parser = argparse.ArgumentParser()
    patrol = parser.add_mutually_exclusive_group()
    patrol.add_argument('--patrol-upgrade', metavar='BASE_REF')
    patrol.add_argument('--patrol-concurrency', action='store_true')
    for flag in ('http', 'browser', 'mx-browser', 'mx-auth'):
        parser.add_argument('--' + flag, action='store_true')
    args = parser.parse_args()
    focus = args.mx_browser
    mx = args.mx_auth or focus
    modules = 'meli_accounts,meli_token_sync,meli_bff,meli_optimization' if mx else 'meli_optimization'
    tags = ','.join('/' + name for name in modules.split(','))
    if focus:
        tags = ','.join('/meli_optimization:' + name for name in (
            'WorkbenchBrowserCase.test_local_screening_preview',
            'WorkbenchBrowserCase.test_local_screening_result',
            'WorkbenchBrowserCase.test_switch_store_in_workbench',
            'WorkbenchBrowserCase.test_screening_batch_shows_saved_results_and_opens_original_record',
        ))
    http_test = args.http or focus
    browser_test = args.browser or focus
    env = {k: v for k, v in os.environ.items() if not k.startswith(('PG', 'ODOO_', 'MELI_MX_', 'MELI_NODE_ROLE', 'MERCADO_API_'))}
    with tempfile.TemporaryDirectory(prefix='optimization-odoo-') as tmp:
        path = pathlib.Path(tmp)
        socket_dir = path / 'socket'
        socket_dir.mkdir()
        subprocess.run([str(PG / 'initdb'), '-D', str(path / 'pg'), '-U', 'odoo_test', '--auth=trust', '--encoding=UTF8', '--locale=C'], env=env, check=True, stdout=subprocess.DEVNULL)
        started = False
        try:
            subprocess.run([str(PG / 'pg_ctl'), '-D', str(path / 'pg'), '-l', str(path / 'pg.log'), '-o', f"-k {socket_dir} -p 55439 -c listen_addresses=''", '-w', 'start'], env=env, check=True, stdout=subprocess.DEVNULL)
            started = True
            (path / 'sitecustomize.py').write_text("import socket\n_orig=socket.socket.connect\ndef connect(self,address):\n if self.family != socket.AF_UNIX and not (self.family == socket.AF_INET and address in [('127.0.0.1', 55440), ('127.0.0.1', 55441), ('127.0.0.1', 55442)]): raise RuntimeError('Network forbidden in disposable optimization tests')\n return _orig(self,address)\nsocket.socket.connect=connect\n")
            env['MELI_BFF_TEST_PORT'] = '55442'
            env['PYTHONPATH'] = str(path)
            env['NO_PROXY'] = '127.0.0.1,localhost'
            command = [str(ROOT / '.venv/bin/python'), str(ROOT / 'odoo-bin')]
            options = ['-c', '/dev/null', '--data-dir=' + str(path / 'odoo-data'), '--db_host=' + str(socket_dir),
                       '--db_port=55439', '--db_user=odoo_test', '--db_password=', '--database=odoo_opt_test',
                       '--db-filter=^odoo_opt_test$', '--without-demo=True', '--max-cron-threads=0', '--workers=0']
            if args.patrol_upgrade is not None or args.patrol_concurrency:
                # Both probes need only the private Unix socket, no HTTP fixtures.
                (path / 'sitecustomize.py').write_text(
                    "import socket, sys\n"
                    "def restrict(event, args):\n"
                    "    if event == 'socket.connect' and args[0].family != socket.AF_UNIX:\n"
                    "        raise RuntimeError('Network forbidden in patrol probes')\n"
                    "sys.addaudithook(restrict)\n")
                if args.patrol_concurrency:
                    opts = [*options, addon_paths(ROOT / 'deploy/mercado/addons'), '--no-http']
                    subprocess.run([*command, *opts, '--init=meli_optimization,meli_token_sync', '--stop-after-init'],
                                   cwd=ROOT, env=env, check=True)
                    probe = pathlib.Path(__file__).resolve().with_name('patrol_concurrency_probe.py')
                    script = f"import runpy\nrunpy.run_path({str(probe)!r})['probe'](env, {str(path)!r})\n"
                    return subprocess.run([*command, 'shell', *opts], input=script, text=True,
                                          cwd=ROOT, env=env).returncode
                return run_upgrade(path, env, command, options, args.patrol_upgrade)
            args = [*command, *options, addon_paths(ROOT / 'deploy/mercado/addons'), '--init=' + modules,
                    '--test-enable', '--test-tags=' + tags + ('' if http_test else ',-optimization_http')
                    + ('' if browser_test else ',-optimization_browser'), '--stop-after-init',
                    *(['--http-interface=127.0.0.1', '--http-port=55440'] if http_test else ['--no-http']),
                    '--screenshots=' + str(ROOT / '.superpowers/sdd/operations-workbench/browser')]
            return subprocess.run(args, cwd=ROOT, env=env).returncode
        finally:
            if started:
                subprocess.run([str(PG / 'pg_ctl'), '-D', str(path / 'pg'), '-m', 'fast', '-w', 'stop'], env=env, check=True, stdout=subprocess.DEVNULL)

if __name__ == '__main__':
    raise SystemExit(main())
