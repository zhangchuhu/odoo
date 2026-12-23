"""Local request-bound socket transport. It does not isolate same-UID processes."""
import argparse
import json
import os
import re
from pathlib import Path
import socket
import stat
import struct
import sys
from .gallery_diagnostics import bridge_detail
from .research_bridge_protocol import handle_message, staged_complete, valid_step, _PLAN_GUIDANCE, _PROFILE_HINTS, _VISUAL_REJECTIONS

_MAX = 23 * 1024 * 1024
CALL_TIMEOUT = 600


def _read(sock, count):
    parts=[]
    while count:
        part=sock.recv(min(count,65536))
        if not part: raise ValueError('Incomplete message')
        parts.append(part);count-=len(part)
    return b''.join(parts)


def _recv(sock, cap):
    length=struct.unpack('!I',_read(sock,4))[0]
    if length>cap: raise ValueError('Message too large')
    return _read(sock,length)


def _send(sock,data):
    sock.sendall(struct.pack('!I',len(data))+data)


class Server:
    def __init__(self,path,bridge,on_event=None):
        self.path=Path(path);self.bridge=bridge;self.sock=None;self.on_event=on_event
    def __enter__(self):
        parent=self.path.parent
        info=parent.stat()
        if not self.path.is_absolute() or parent.is_symlink() or info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700:
            raise ValueError('Private socket directory required')
        if os.path.lexists(self.path): raise FileExistsError('Socket path occupied')
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            self.sock.bind(str(self.path));os.chmod(self.path,0o600);self.sock.listen(4);self.sock.settimeout(1)
        except BaseException:
            self.sock.close();self.sock=None
            raise
        return self
    def serve_once(self):
        try: conn,_=self.sock.accept()
        except socket.timeout: return False
        with conn:
            conn.settimeout(CALL_TIMEOUT)
            try:
                raw=_recv(conn,_MAX)
                result=handle_message(self.bridge,raw)
                if self.on_event:
                    try:
                        from .research_return_bridge import _FIELDS
                        message=json.loads(raw);operation=message.get('operation') if isinstance(message,dict) else None
                        if operation in _FIELDS:
                            response=json.loads(result)
                            self.on_event(operation,response.get('accepted') is True)
                            detail = bridge_detail(operation, message, response)
                            if detail:
                                self.on_event(operation + ':' + detail, True)
                            step = response.get('step')
                            if operation in ('search_next', 'search_save', 'search_term_pending', 'search_term_save', 'detail_next', 'detail_save') and isinstance(step, dict):
                                stage = step.get('stage')
                                if stage not in ('search', 'detail', 'visual', 'pagination', 'finished', 'finish', 'complete',
                                                 'interrupted', 'awaiting_term', 'round_end', 'visual_batch', 'paused'):
                                    stage = 'other'
                                self.on_event(operation + ':stage_' + stage, True)
                                if stage == 'awaiting_term':
                                    info = step.get('pending_diagnostic', {})
                                    for field in ('query_index', 'nonempty_batches', 'repeated_batches'):
                                        value = info.get(field) if isinstance(info, dict) else None
                                        if type(value) is int and value >= 0:
                                            self.on_event(f'{operation}:pending_{field}_{value}', True)
                                diagnostic = step.get('receipt', {}).get('diagnostic')
                                from .term_search import _valid_diagnostic
                                if operation == 'search_term_save' and _valid_diagnostic(diagnostic):
                                    self.on_event(operation + ':viewport_' + diagnostic['code'], True)
                                reason = step.get('reason')
                                if stage == 'interrupted' and reason in ('read_failure', 'timeout'):
                                    self.on_event(operation + ':reason_' + reason, True)
                            if operation=='submit_visual_verdict' and response.get('accepted') is False and response.get('code') in {*_VISUAL_REJECTIONS.values(),'visual_unknown'}:
                                self.on_event(operation+':'+response['code'],False)
                    except (ValueError,TypeError,UnicodeDecodeError,OSError): pass
            except (ValueError,OSError): result=b'{"accepted":false}'
            try: _send(conn,result)
            except OSError: pass
        return True
    def __exit__(self,*args):
        if self.sock: self.sock.close();self.sock=None
        try: self.path.unlink()
        except FileNotFoundError: pass


def send(path,message):
    raw=json.dumps(message,ensure_ascii=False,allow_nan=False).encode()
    if len(raw)>_MAX: raise ValueError('Message too large')
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        conn.settimeout(CALL_TIMEOUT);conn.connect(str(path));_send(conn,raw)
        response=json.loads(_recv(conn,65536))
    allowed=({'accepted':True},{'accepted':False}, {'accepted':False,'code':'invalid_plan','guidance':_PLAN_GUIDANCE})
    if message.get('operation') == 'gallery_advance':
        from .research_bridge_protocol import valid_gallery_response
        if response == {'accepted':False} or valid_gallery_response(response):
            return response
        raise ValueError('Invalid gallery response')
    if staged_complete(message.get('operation'),response):
        return response
    if (message.get('operation') in ('seal_suggestions','generate_search_terms') and isinstance(response,dict)
            and set(response)=={'accepted','code','guidance'} and response['accepted'] is False
            and response['code']=='invalid_profile' and response['guidance'] in _PROFILE_HINTS):
        return response
    binding=(message.get('operation')=='binding_status' and isinstance(response,dict) and set(response)=={'accepted','binding'} and response['accepted'] is True and isinstance(response['binding'],dict))
    prior=(message.get('operation')=='prior_lease_status' and isinstance(response,dict) and set(response)=={'accepted','inactive'} and response['accepted'] is True and type(response['inactive']) is bool)
    visual = (message.get('operation') in ('visual_batch_next','visual_batch_save','visual_candidate_status','submit_visual_verdict')
              and isinstance(response,dict) and set(response)=={'accepted','visual'}
              and response['accepted'] is True and isinstance(response['visual'],dict))
    visual_rejected=(message.get('operation')=='submit_visual_verdict' and isinstance(response,dict)
              and set(response)=={'accepted','code'} and response['accepted'] is False
              and response['code'] in {*_VISUAL_REJECTIONS.values(),'visual_unknown'})
    home_key = {'search_next':'step','search_save':'step','search_term_save':'step','search_term_pending':'step','detail_next':'step', 'detail_save':'step', 'generate_search_terms':'selection', 'seal_suggestions':'selection', 'home_expansion_options':'expansion',
                'reserve_captcha_attempt':'captcha', 'arm_home_verification':'watch', 'candidate_failure':'failure'}.get(message.get('operation'))
    home = (home_key is not None and isinstance(response,dict) and set(response)=={'accepted',home_key}
            and response['accepted'] is True and isinstance(response[home_key],dict)
            and (home_key != 'step' or valid_step(response[home_key])))
    if response not in allowed and not binding and not prior and not visual and not visual_rejected and not home: raise ValueError('Invalid response')
    return response


def _gallery_export(path, name):
    """Read exactly the completed Chrome download confirmed by the operator."""
    response = send(path, dict(operation='binding_status', data={}))
    step = response.get('binding', {}).get('gallery_step') or {}
    identity = step.get('identity', '')
    prefix = step.get('export_prefix', '')
    if (response.get('accepted') is not True or step.get('stage') != 'manifest'
            or not re.fullmatch(r'shein-us:[0-9]+', identity)
            or prefix != 'shein-gallery-' + identity.split(':')[1] + '-'
            or not re.fullmatch(re.escape(prefix) + r'[0-9a-f]{32}(?: \([1-9][0-9]*\))?\.json', name)):
        raise ValueError('Not a current gallery export')
    start = Path(path).stat().st_ctime_ns
    directory = os.open(Path.home()/'Downloads', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            before = os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or not 0 < before.st_size <= _MAX
                    or before.st_mtime_ns < start or before.st_uid != os.getuid()):
                raise ValueError('Stale or invalid export')
            raw = stream.read(_MAX+1)
            after = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if (len(raw) != before.st_size or not os.path.samestat(before, after)
                    or before.st_ctime_ns != after.st_ctime_ns or before.st_mtime_ns != after.st_mtime_ns):
                raise ValueError('Download changed')
    finally:
        os.close(directory)
    message = json.loads(raw)
    data = message.get('data') if isinstance(message, dict) else None
    if (not isinstance(data, dict) or set(message) != {'operation', 'data'}
            or message['operation'] != 'direct_gallery_manifest' or set(data) != {'identity', 'observation'}
            or data['identity'] != identity or not isinstance(data['observation'], dict)
            or data['observation'].get('identity') != identity):
        raise ValueError('Wrong gallery packet')
    return message


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--socket', required=True)
    shortcut = parser.add_mutually_exclusive_group()
    shortcut.add_argument('--operation', choices=('binding_status', 'search_next', 'gallery_advance'))
    shortcut.add_argument('--gallery-unavailable', metavar='SHEIN_IDENTITY')
    shortcut.add_argument('--gallery-export', metavar='BASENAME')
    parser.add_argument('--attempt-id')
    args = parser.parse_args()
    try:
        if args.attempt_id is not None and (not args.gallery_unavailable or not re.fullmatch('[a-f0-9]{32}', args.attempt_id)):
            raise ValueError('Invalid gallery attempt')
        if args.gallery_unavailable is not None:
            if not re.fullmatch(r'shein-us:[0-9]+', args.gallery_unavailable):
                raise ValueError('Invalid SHEIN identity')
            message = {'operation':'candidate_failure', 'data':{
                'identity':args.gallery_unavailable, 'stage':'gallery', 'code':'gallery_not_available'}}
            if args.attempt_id:
                message['data']['attempt_id'] = args.attempt_id
        elif args.gallery_export is not None:
            message = _gallery_export(args.socket, args.gallery_export)
        elif args.operation:
            message = {'operation': args.operation, 'data': {}}
        else:
            raw = sys.stdin.buffer.read(_MAX+1)
            if len(raw) > _MAX:
                raise ValueError('Message too large')
            message = json.loads(raw)
        response = send(args.socket, message)
        print(json.dumps(response,separators=(',',':')))
        return 0 if response['accepted'] else 1
    except Exception:
        print('{"accepted":false}')
        return 1

if __name__=='__main__': raise SystemExit(main())
