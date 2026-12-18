#!/usr/bin/env python3
"""Local Minis peer messaging. Remote Paseo routing is documented in SKILL.md."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4


def sid(value):
    """Session id in canonical form: uppercase UUID.

    minis-sessions-cli is case-sensitive for session ids and reports them in
    uppercase, so session ids keep this form everywhere they reach the CLI.
    """
    try:
        return str(UUID(value)).upper()
    except (ValueError, AttributeError, TypeError):
        raise argparse.ArgumentTypeError('需要完整 UUID') from None


def mid(value):
    """Message id in canonical form: lowercase UUID.

    Message ids live in their own namespace and are always lowercase, so the
    envelope `id` and `in_reply_to` compare as plain strings.
    """
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise argparse.ArgumentTypeError('需要完整 UUID') from None


def new_id():
    """Generate a canonical lowercase message id."""
    return str(UUID(str(uuid4())))


def build_meta(sender, target, msg_id, in_reply_to=None, request_reply=False):
    """Build the MINIS-CHAT/1 envelope metadata.

    `from`/`to` are session ids (uppercase, the form the CLI expects);
    `id`/`in_reply_to` are message ids (lowercase canonical).
    """
    meta = {'kind': 'reply' if in_reply_to else 'message', 'id': mid(msg_id),
            'from': sid(sender), 'to': sid(target)}
    if in_reply_to:
        meta['in_reply_to'] = mid(in_reply_to)
    if request_reply:
        meta['reply_requested'] = True
    return meta


def cli(action, *args):
    try:
        r = subprocess.run(['minis-sessions-cli', action, *args, '-q'],
                           capture_output=True, text=True, timeout=30)
        data = json.loads(r.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise RuntimeError(f'{action}: 无法读取 CLI 响应（{type(e).__name__}）') from None
    while isinstance(data, dict):
        if data.get('ok') is False or data.get('error'):
            error = data.get('error_code') or data.get('error') or 'rejected'
            if isinstance(error, dict):
                error = error.get('error_code') or 'rejected'
            raise RuntimeError(f'{action}: {error}')
        if not isinstance(data.get('data'), dict):
            break
        data = data['data']
    if r.returncode or not isinstance(data, dict):
        raise RuntimeError(f'{action}: CLI 失败，退出码 {r.returncode}')
    return data


def status(target=None):
    data = cli('status', *(['--id', target] if target else []))
    if (not data.get('session_id') or
            (target and sid(data['session_id']) != target) or
            (not target and data.get('id_source') != 'current_session')):
        raise RuntimeError('无法确认会话身份')
    return data


def send(a):
    here = status()
    sender = sid(here['session_id'])
    if sender == a.target:
        raise RuntimeError('拒绝向当前会话发消息')
    if status(a.target).get('parent_session_id'):
        raise RuntimeError('目标是隐藏子会话；请让其父会话使用 subagent_task')
    body = a.text if a.text is not None else Path(a.file).read_text(encoding='utf-8')
    if not body.strip() or '\0' in body or len(body.encode('utf-8')) > 64000:
        raise RuntimeError('正文须非空、不含 NUL，且不超过 64000 UTF-8 字节')
    msg_id = new_id()
    meta = build_meta(sender, a.target, msg_id, a.in_reply_to, a.request_reply)
    prompt = 'MINIS-CHAT/1 ' + json.dumps(meta) + '\n\n' + body
    try:
        result = cli('send', prompt, '--session', a.target, '--source', 'minis-chat')
        if result.get('ok') is not True or result.get('session_id', '').upper() != a.target:
            raise RuntimeError('无法核实投递回执')
    except RuntimeError as e:
        raise RuntimeError(f'{e}；先用 messages 核对 {msg_id}，不要盲目重发') from None
    return {**meta, 'dispatch_status': result.get('status'),
            'queued': result.get('queued'), 'queue_position': result.get('queue_position')}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='cmd', required=True)
    sub.add_parser('whoami')
    sub.add_parser('list').add_argument('--limit', type=int, default=20, choices=range(1, 101), metavar='1..100')
    sub.add_parser('status').add_argument('target', type=sid)
    m = sub.add_parser('messages')
    m.add_argument('target', type=sid)
    m.add_argument('--offset', type=int, default=0)
    m.add_argument('--limit', type=int, default=10, choices=range(1, 101), metavar='1..100')
    s = sub.add_parser('send')
    s.add_argument('target', type=sid)
    content = s.add_mutually_exclusive_group(required=True)
    content.add_argument('--text')
    content.add_argument('--file')
    reply = s.add_mutually_exclusive_group()
    reply.add_argument('--request-reply', action='store_true')
    reply.add_argument('--in-reply-to', type=mid)
    a = p.parse_args()
    try:
        if a.cmd == 'whoami':
            data = status()
            out = {k: data[k] for k in ('session_id', 'parent_session_id') if k in data}
        elif a.cmd == 'list':
            out = cli('list', '--limit', str(a.limit))
        elif a.cmd == 'status':
            d = status(a.target)
            out = {k: d[k] for k in ('session_id', 'title', 'is_running', 'parent_session_id', 'delivery_state', 'termination_reason') if k in d}
        elif a.cmd == 'messages':
            if a.offset < 0:
                raise RuntimeError('offset 不能为负数')
            out = cli('messages', '--id', a.target, '--full', '--offset', str(a.offset), '--limit', str(a.limit))
        else:
            out = send(a)
        print(json.dumps(out, ensure_ascii=False))
    except (RuntimeError, OSError, ValueError, argparse.ArgumentTypeError) as e:
        p.exit(1, f'{e}\n')


if __name__ == '__main__':
    main()
