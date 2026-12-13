"""Mac-only rehearsal. Read the live DB and restore into a private, socket-only temporary cluster."""
import configparser
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import time
import psycopg2

ROOT = Path('/Users/hugo_1/Workspace/PythonProject/odoo')
PG = Path('/opt/homebrew/opt/postgresql@16/bin')
SQL = Path(__file__).with_name('2026-12-13-mercado-manifest.sql').resolve()


def run(*args, **kwargs):
    return subprocess.run([PG / args[0], *args[1:]], check=True, **kwargs)


def main():
    os.umask(0o077)
    config = configparser.ConfigParser(interpolation=None)
    config.read(ROOT / '.local/odoo.conf')
    c = config['options']
    if (c['db_host'], c['db_port'], c['db_name'], c['db_user']) != ('127.0.0.1', '5433', 'mercado', 'ubuntu'):
        raise SystemExit('Unexpected source, stopping')
    env = {k:v for k,v in os.environ.items() if not k.startswith('PG')}
    src = ['-h','127.0.0.1','-p','5433','-U','ubuntu','-d','mercado']
    with tempfile.TemporaryDirectory(prefix='mercado-trial-', dir='/tmp') as work:
        work = Path(work)
        db = work / 'pgdata'
        pw = work / 'pgpass'
        pw.write_text('127.0.0.1:5433:mercado:ubuntu:' + c['db_password'].replace('\\','\\\\').replace(':','\\:') + '\n')
        src_env = dict(env, PGPASSFILE=str(pw))
        archive = work / 'mercado.dump'
        with psycopg2.connect(host='127.0.0.1', port=5433, dbname='mercado', user='ubuntu',
                              password=c['db_password'], connect_timeout=5) as conn:
            conn.set_session(isolation_level='REPEATABLE READ', readonly=True)
            with conn.cursor() as cur:
                cur.execute("SELECT current_setting('cluster_name'), inet_server_port(), pg_is_in_recovery(),pg_export_snapshot()")
                name,port,standby,snap = cur.fetchone()
                if (name,port,standby) != ('',5433,False):
                    raise SystemExit('Source identity mismatch')
                start = time.monotonic()
                run('pg_dump','-w',*src,'--snapshot='+snap,'-Fc','-Z1','--no-owner','--no-acl',
                    '--lock-wait-timeout=5s','-f',archive,env=src_env)
                print('dump seconds', round(time.monotonic()-start,2), 'bytes',archive.stat().st_size,flush=True)
                manifest = SQL.read_text().replace('SET LOCAL lock_timeout', "SET TRANSACTION SNAPSHOT '"+snap+"';\nSET LOCAL lock_timeout",1)
                before = run('psql','-XqAtw',*src, input=manifest,text=True,stdout=subprocess.PIPE,env=src_env).stdout
        conn.close()
        pw.unlink()
        run('initdb','-D',db,'-U','trial_admin','--locale=en_US.UTF-8','-E','UTF8',
            '--auth-host=reject','--auth-local=trust',env=env,stdout=subprocess.DEVNULL)
        dst = ['-h',str(work),'-p','55439','-w','-XqAt','-v','ON_ERROR_STOP=1']
        run('pg_ctl','-D',db,'-l',work/'log','-o',f"-p 55439 -k {work} -c listen_addresses='' -c unix_socket_permissions=0700",'-w','start',env=env)
        try:
            run('psql',*dst,'-U','trial_admin','-d','postgres','-c','CREATE ROLE mercado_app LOGIN',
                '-c','CREATE DATABASE mercado OWNER mercado_app TEMPLATE template0',env=env)
            start = time.monotonic()
            run('pg_restore','-h',work,'-p','55439','-w','-U','trial_admin','--role=mercado_app',
                '--exit-on-error','--no-owner','--no-acl','-d','mercado',archive,env=env)
            print('restore seconds',round(time.monotonic()-start,2),flush=True)
            dst += ['-U','mercado_app','-d','mercado']
            after = run('psql',*dst,'-f',SQL,text=True,stdout=subprocess.PIPE,env=env).stdout
            for txt in (before,after):
                print('tables',txt.count('rows.'),'sequences',txt.count('seq.'),
                      [x for x in txt.splitlines() if x.startswith(('images|','image_digest_errors|','invalid_indexes|'))])
            diff = sorted({x.split('|')[0] for x in set(before.splitlines()) ^ set(after.splitlines())})
            print('differing keys', len(diff),diff[:15])
            refs=run('psql',*dst,'-c','SELECT DISTINCT store_fname,checksum FROM ir_attachment WHERE store_fname IS NOT NULL',
                      text=True,stdout=subprocess.PIPE,env=env).stdout.splitlines()
            base=(Path(c['data_dir'])/'filestore/mercado').resolve()
            bad=0
            for ref in refs:
                f,h=ref.split('|')
                p=(base/f).resolve()
                if not p.is_relative_to(base) or not p.is_file() or hashlib.sha1(p.read_bytes()).hexdigest()!=h:
                    bad+=1
            print('attachment references',len(refs),'errors',bad)
            if before!=after or bad or not {'invalid_indexes|0','image_digest_errors|0'} <= set(after.splitlines()):
                raise SystemExit('Review differences')
        finally:
            run('pg_ctl','-D',db,'-m','fast','-w','stop',env=env)
    print('private rehearsal directory removed', not work.exists())


if __name__ == '__main__':
    main()
