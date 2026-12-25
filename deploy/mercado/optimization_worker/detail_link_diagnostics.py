"""Bound, non-authoritative SHEIN detail observations. Never store raw browser text."""
from contextlib import closing
import json
import sqlite3

STAGES = {'title':'商品标题', 'initial':'图库初始化', 'photo':'原图读取',
          'confirm':'图库复核', 'metadata':'商品信息', 'submit':'清单提交'}
CODES = frozenset("""
    started reselect video_to_photo video_switch_stuck selection_stuck duplicate_source slide_unstable thumbnail_changed
    gallery_image_not_loaded gallery_thumbnail_only gallery_source_untrusted gallery_not_visible
    gallery_ambiguous gallery_viewer_image_missing gallery_viewer_unsettled gallery_viewer_video
    gallery_order_unverified gallery_changed initial_timeout item_mismatch url_changed
    thumbs_missing bridge_error receipt_rejected unexpected
""".split())


def record(private, epoch, command, result, reason):
    # Diagnostics must not hold up or fail the real receipt. Bind the insert to
    # the current attempt, including when a late native process finishes.
    try:
        with closing(sqlite3.connect(private/'detail-tabs.sqlite3', timeout=0.1)) as db, db:
            return bool(db.execute("""INSERT INTO events(job,number,command,result,win,tab,reason)
                SELECT job,number,?,?,win,tab,? FROM tabs WHERE attempt=?
                AND result IN ('created','reused')""", (command, result, reason, epoch)).rowcount)
    except sqlite3.Error:
        return False


def step(private, epoch, data):
    if not isinstance(data, dict):
        return False
    stage, code = data.get('stage'), data.get('code')
    if not isinstance(stage, str) or stage not in STAGES or not isinstance(code, str) or code not in CODES:
        return False
    pos, total, ms = (data.get(k) for k in ('position', 'total', 'elapsed_ms'))
    if not all(type(v) is int for v in (pos, total, ms)) or not (0 <= pos <= total <= 100 and 0 <= ms <= 300000):
        return False
    safe = dict(stage=stage, code=code, position=pos, total=total, elapsed_ms=ms)
    return record(private, epoch, 'detail_step', stage, json.dumps(safe, separators=(',', ':')))


LABELS = {
    'started':'已开始', 'reselect':'再次选择缩略图', 'selection_stuck':'未切换到目标图',
    'duplicate_source':'原图重复', 'slide_unstable':'大图未稳定', 'gallery_thumbnail_only':'未找到合格主图',
    'video_to_photo':'已尝试从视频切换到首张照片', 'video_switch_stuck':'仍停留在视频',
    'gallery_image_not_loaded':'大图未加载', 'gallery_changed':'图库已变化',
    'bridge_error':'原生通信失败', 'receipt_rejected':'原图清单被拒收',
}


def last_step(private, job, number):
    try:
        with closing(sqlite3.connect(private/'detail-tabs.sqlite3', timeout=0.1)) as db:
            row = db.execute("""SELECT command,result,reason FROM events
                WHERE job=? AND number=? AND command IN ('detail_target','detail_step','detail_receipt')
                ORDER BY rowid DESC LIMIT 1""", (job, number)).fetchone()
        if not row:
            return '未观察到扩展授权请求'
        command, result, reason = row
        if command != 'detail_step':
            return {'detail_target':'页面授权', 'detail_receipt':'清单接收'}[command] + ' ' + reason
        data = json.loads(reason)
        pos = f" {data['position']}/{data['total']}" if data['position'] else ''
        label = LABELS.get(data['code'], '')
        return f"{STAGES[result]}{pos} {label} {data['code']} ({data['elapsed_ms']}ms)"
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return '诊断记录不可用'
