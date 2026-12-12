"""Launch one native Chrome CUA session for a direct-link job, accept only extension photo evidence."""
import json
import logging
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit

from . import detail_link_tabs as tabs
from .interactive_dispatcher import codex_settings
from .research_capability_probe import chrome_event_verified

LOG = logging.getLogger(__name__)


class WindowUnavailable(Exception):
    pass


class Verification(Exception):
    pass


def marked_link(url, attempt):
    parts = urlsplit(url)
    fragment = (parts.fragment+'&' if parts.fragment else '')+'odoo-detail-link='+attempt
    return urlunsplit(parts._replace(fragment=fragment))


def capture(job, private, check_active):
    attempt = secrets.token_hex(16)
    directory = private/'detail-links'/attempt
    directory.mkdir(mode=0o700,parents=True)
    target = job.target
    url = job.url
    settings = codex_settings(dict(home=str(Path.home()/'.codex'),cwd=str(Path(__file__).resolve().parents[3]),
        computer_use_cwd=str(Path.home()/'.codex/computer-use'),proxy='http://127.0.0.1:7897'))
    env = {k:os.environ[k] for k in ('HOME','TMPDIR','LANG','LC_ALL') if k in os.environ}
    env.update(settings['env'],PATH='/opt/homebrew/bin:/usr/bin:/bin')
    prompt = (
        '仅使用 cua_repl.js 操作 macOS 原生 Chrome。第一次调用严格为 let app = await cua.getApp("Google Chrome"); '
        '采集扩展已经激活专用窗口与商品标签。检查当前商品 ID 和地址栏的任务标记，再点击“采集此商品到公司图库”。'
        '严禁新建窗口或标签、重新导航、关闭页面、操作其他标签、注入脚本或使用 shell。'
        '如当前未聚焦正确商品，再获取 Chrome 窗口一次，仍未匹配就回复 WINDOW_UNAVAILABLE。'
        '如果看到登录或平台验证，请保留原页并回复 WAIT_VERIFICATION。'
        '若按钮缺失回复 EXTENSION_UNAVAILABLE，看到“Temu 规格首图或图片顺序不匹配”回复 TEMU_GALLERY_MISMATCH，其他按钮报错回复 RECEIPT_FAILED。'
        '不要编写或推测图片清单。其余异常报告实际错误。\n目标平台、商品与导航链接：'+
        json.dumps([target['platform'],target['item'],url],ensure_ascii=False))
    command=['/opt/homebrew/bin/codex','exec','-c',settings['mcp_override'],'--disable','shell_tool','--disable',
             'unified_exec','--skip-git-repo-check','--ephemeral','--json','-']
    reasons = {
        'WINDOW_UNAVAILABLE':'无法定位普通 Chrome 采集窗口',
        'NAVIGATION_FAILED':'普通 Chrome 未能打开目标商品详情页',
        'PRODUCT_UNAVAILABLE':'平台显示目标商品不可用',
        'TEMU_GALLERY_MISMATCH':'Temu 规格首图或图片顺序不匹配，请核对所选颜色及商品链接',
        'RECEIPT_FAILED':'采集按钮已触发，但扩展回传失败',
    }
    prompt += '\n出现其他错误时请根据实际观察以以下之一结束：' + '，'.join(f'{key}（{value}）' for key,value in reasons.items())
    status = {'reason':None,'native' :False,'wait':False,'extension':False}
    def read_events(pipe):
        with pipe:
            for line in pipe:
                try:
                    item=json.loads(line).get('item',{})
                    if chrome_event_verified(item):
                        status['native']=True
                        LOG.info('detail_link job=%s native_chrome_verified',job_id)
                    if item.get('type')=='agent_message':
                        msg=item.get('text','').strip()
                        for key in reasons:
                            if key in msg:
                                status['reason']=key
                        status['wait'] |= 'WAIT_VERIFICATION' in msg
                        status['extension'] |= 'EXTENSION_UNAVAILABLE' in msg
                except (ValueError,TypeError):
                    continue
    process=None
    job_id=job.id
    try:
        (directory/'grant').write_text(json.dumps(target))
        tabs.request(private,job,'open',attempt)
        deadline = time.monotonic()+85
        while time.monotonic()<deadline:
            check_active()
            binding=tabs.row(private,job_id)
            if binding['result']: break
            time.sleep(0.5)
        if binding['result']=='verification':
            raise Verification('等待平台验证 · 原采集页已保留')
        if binding['result'] not in ('created','reused'):
            raise RuntimeError(binding.get('reason') or '专用窗口协调扩展未应答')
        job.write({'message':f"第 {binding['number']} 次执行 · {binding['reason']}"})
        job.env.cr.commit()
        LOG.info('detail_link job=%s attempt=%s window=%s tab=%s %s',job_id,binding['number'],binding['win'],binding['tab'],binding['result'])
        prompt += '\n目标地址栏标记：odoo-detail-link='+binding['owner']
        process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                 cwd=settings['cwd'],env=env,start_new_session=True)
        LOG.info('detail_link job=%s codex_pid=%s',job_id,process.pid)
        reader=threading.Thread(target=read_events,args=(process.stdout,),daemon=True)
        reader.start()
        process.stdin.write(prompt.encode()); process.stdin.close()
        deadline=time.monotonic()+300
        while process.poll() is None:
            check_active()
            if time.monotonic()>deadline:
                raise RuntimeError('Codex 操作原生 Chrome 超时，请重试')
            if status['native'] and (directory/'receipt').is_file():
                break
            time.sleep(1)
        if process.poll() is not None:
            reader.join(4)
        if not status['native']:
            raise RuntimeError('未获得 Codex 原生 Chrome 窗口回执，请检查电脑操作权限')
        if (directory/'receipt').is_file():
            return json.loads((directory/'receipt').read_text())
        if status['wait']:
            raise Verification('等待人工验证，请在原生 Chrome 完成验证后点击重试')
        if status['extension']:
            raise RuntimeError('原生 Chrome 未加载当前版本采集器，请重载对应扩展后重试')
        if status['reason']=='WINDOW_UNAVAILABLE':
            raise WindowUnavailable(reasons[status['reason']])
        if status['reason']:
            raise RuntimeError(reasons[status['reason']])
        raise RuntimeError('Codex 已结束，未收到当前商品的扩展原图清单')
    finally:
        if process and process.poll() is None:
            os.killpg(process.pid,signal.SIGTERM)
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid,signal.SIGKILL)
                process.wait()
        tabs.end_attempt(private,job_id,attempt)
        shutil.rmtree(directory,ignore_errors=True)
