"""Exercise the group chat messager UI with anonymous, intercepted APIs. Never sends to Telegram."""
import asyncio
import copy
import json
import os
import re
import sys
from email.parser import BytesParser
from email.policy import default as email_policy
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = os.environ.get('CHECKIN_TEST_URL', 'http://127.0.0.1:8577')
OUT = ROOT / 'audit' / 'ui-messager'
OUT.mkdir(parents=True, exist_ok=True)


async def main():
    cfg = {
        'schedule': {'enabled': True, 'time': '09:00', 'timezone': 'Asia/Hong_Kong'},
        'accounts': [
            {
                'name': '示例账号甲',
                'groups': [
                    {'chat': '-101', 'title': '日常交流群', 'method': 'text', 'message': '签到'},
                ],
            }
        ],
    }
    synthetic_cats = {}
    for cat_key, cat_cn in (('cold_joke', '冷笑'), ('soup', '鸡汤'), ('skit', '段子'), ('meme', '热梗')):
        synthetic_cats[cat_key] = [
            [f'匿名夹具{cat_cn}第{idx:03d}条短句']
            for idx in range(1, 651)
        ]
    messager_data = {
        'ok': True,
        'tasks': [],
        'local_corpus': {
            'available': True,
            'count': 2600,
            'categories': synthetic_cats,
        },
        'corpus_files': [],
        'today': '2026-12-01',
        'today_counts': {'示例账号甲::-101': 2},
        'today_task_counts': {},
        'daily_runs': {},
        'checkin_schedule': {
            'enabled': True,
            'time': '09:00',
            'timezone': 'Asia/Hong_Kong',
            'buffer_minutes': 30,
            'avoid_start': '08:30',
            'avoid_end': '09:30',
        },
        'today_task_counts': {},
        'upcoming_reservations': [],
        'scheduler': {'active': True, 'error': ''},
        'auth': {
            'enforced': True,
            'account_count': 2,
            'authorized_count': 1,
            'known_uid_count': 1,
            'has_any_active_license': True,
            'license_count': 1,
            'corrupted_license_file': False,
            'clock_rollback_detected': False,
            'accounts': {
                '示例账号甲': {
                    'account': '示例账号甲', 'uid': '711111111', 'uid_known': True,
                    'uid_source': 'test', 'authorized': True, 'status': 'active',
                    'jti': 'demo_1', 'expires_at': 0, 'expires_label': '永久有效',
                    'permanent': True, 'note': '示例授权', 'reason': '',
                },
                '示例账号乙': {
                    'account': '示例账号乙', 'uid': '', 'uid_known': False,
                    'uid_source': '', 'authorized': False, 'status': 'uid_unknown',
                    'jti': '', 'expires_at': 0, 'expires_label': '待识别真实 UID',
                    'permanent': False, 'note': '', 'reason': '尚未缓存 UID',
                },
            },
            'licenses': [
                {
                    'jti': 'demo_1', 'kid': 'k1', 'uids': ['711111111'],
                    'iat': 1760000000, 'nbf': 0, 'exp': 0, 'permanent': True,
                    'expires_label': '永久有效', 'note': '示例授权', 'status': 'active',
                }
            ],
            'revocation': {
                'seq': 1, 'synced_at': 1760000000, 'synced_label': '2026-12-01 09:00 UTC',
                'revoked_jti_count': 0, 'revoked_uid_count': 0, 'last_error': '',
            },
        },
        'state': {
            'run_id': None,
            'status': 'idle',
            'phase': '',
            'task': None,
            'sent_count': 0,
            'total_count': 0,
            'next_send_at': None,
            'stop_reason': '',
            'risk_error': '',
            'logs': [],
        },
        'guardrails': {
            'min_interval_seconds': 3,
            'max_interval_seconds': 86400,
            'default_interval_min': 5,
            'default_interval_max': 15,
            'max_total_count': 5000,
            'default_batch_size': 10,
            'max_batch_size': 500,
            'max_messages_pool': 50000,
            'max_corpus_file_lines': 100000,
            'max_corpus_files': 100,
            'rest_min_floor': 10,
            'max_rest_seconds': 86400,
            'max_windows': 12,
            'checkin_buffer_minutes': 30,
        },
    }
    status = {
        'today': '2026-12-01',
        'busy': False,
        'accounts': [
            {
                'name': '示例账号甲',
                'status': '上次已登录',
                'done': 1,
                'total': 1,
                'groups': [{'chat': '-101', 'name': '日常交流群', 'method': 'text', 'confirm': 'success', 'done': True}],
            }
        ],
        'browser': {'visible_available': True},
        'server_time': 1000,
        'progress': {},
        'job': None,
        'probe': {},
        'automation': {'settings': cfg['schedule']},
        'messager': {
            'active': False, 'paused': False, 'status': 'idle', 'sent_count': 0, 'total_count': 0,
            'run_id': None, 'task_id': '', 'queued_count': 0, 'queued_ids': [], 'tasks_summary': [],
            'upcoming_reservations': [],
        },
    }
    remote_state = {'public_url': '', 'deferred_restart': False}
    posts = []
    errors = []

    async def intercept(route):
        req = route.request
        url = urlparse(req.url)
        query = parse_qs(url.query)
        if req.method != 'GET':
            if url.path == '/api/messager/corpus_files/upload':
                raw_buf = req.post_data_buffer or b''
                ctype = req.headers.get('content-type', '')
                msg = BytesParser(policy=email_policy).parsebytes(
                    b'Content-Type: ' + ctype.encode('latin-1') + b'\r\n\r\n' + raw_buf
                )
                uploaded = []
                skipped_long = 0
                for part in (msg.iter_parts() if msg.is_multipart() else []):
                    fname = part.get_filename() or 'corpus.txt'
                    payload_bytes = part.get_payload(decode=True) or b''
                    text_lines = [ln.strip() for ln in payload_bytes.decode('utf-8-sig', errors='replace').splitlines() if ln.strip()]
                    kept = [ln for ln in text_lines if len(ln) <= 500]
                    skipped_long += max(0, len(text_lines) - len(kept))
                    fid = f'cf_{len(messager_data["corpus_files"]) + 1}'
                    entry = {
                        'id': fid,
                        'name': Path(fname).stem or fid,
                        'line_count': len(kept),
                        'unique_count': len(dict.fromkeys(kept)),
                        'bytes': len(payload_bytes),
                        'preview': kept[:8],
                    }
                    messager_data['corpus_files'].insert(0, entry)
                    uploaded.append(entry)
                posts.append({'path': url.path, 'body': {'count': len(uploaded)}})
                return await route.fulfill(json={
                    'ok': True,
                    'uploaded': uploaded,
                    'skipped_too_long': skipped_long,
                    'warnings': [],
                    'corpus_files': copy.deepcopy(messager_data['corpus_files']),
                })
            body = req.post_data_json
            posts.append({'path': url.path, 'body': copy.deepcopy(body)})
            if url.path == '/api/messager/corpus_files/rename':
                fid = str(body.get('id') or '')
                new_name = str(body.get('name') or '').strip()
                for cf in messager_data['corpus_files']:
                    if cf['id'] == fid:
                        cf['name'] = new_name
                for t in messager_data['tasks']:
                    if t.get('corpus_file') == fid:
                        t['corpus_file_name'] = new_name
                return await route.fulfill(json={**messager_data})
            if url.path == '/api/messager/corpus_files/delete':
                fid = str(body.get('id') or '')
                messager_data['corpus_files'] = [cf for cf in messager_data['corpus_files'] if cf['id'] != fid]
                return await route.fulfill(json={'ok': True, 'corpus_files': copy.deepcopy(messager_data['corpus_files'])})
            if url.path == '/api/messager/adjust':
                acc = (body or {}).get('account') if isinstance(body, dict) else None
                resume_after = bool((body or {}).get('resume'))
                def _apply_slot_adj(slot):
                    sent_n = int(slot.get('sent_count') or 0)
                    rem_n = int(body.get('remaining_count') or slot.get('adjustable_remaining') or 1)
                    tot_n = sent_n + rem_n
                    slot['total_count'] = tot_n
                    slot['adjustable_remaining'] = rem_n
                    for k in ('batch_size', 'interval_min_seconds', 'interval_max_seconds', 'rest_min_seconds', 'rest_max_seconds', 'delete_after_seconds'):
                        if k in body and body[k] is not None:
                            slot[k] = int(body[k])
                    if 'stop_time' in body:
                        st_adj = str(body.get('stop_time') or '').strip()
                        slot['stop_time'] = st_adj
                        slot['hard_stop_time'] = st_adj
                    for bk in ('delete_after_enabled', 'show_browser'):
                        if bk in body and isinstance(body[bk], bool):
                            slot[bk] = body[bk]
                    if 'corpus_file' in body:
                        cf_id = str(body['corpus_file'] or '').strip()
                        slot['corpus_file'] = cf_id
                        cf_obj = next((c for c in messager_data['corpus_files'] if c['id'] == cf_id), None)
                        slot['corpus_file_name'] = cf_obj['name'] if cf_obj else ''
                    if resume_after:
                        slot['status'] = 'waiting'
                        slot['paused'] = False
                        slot['next_send_at'] = '1970-01-01T00:18:40Z'
                        slot['phase'] = '已应用调整并恢复发言…'
                if isinstance(messager_data.get('runs'), list) and messager_data['runs']:
                    target_slot = None
                    for r in messager_data['runs']:
                        if not acc or r.get('account') == acc:
                            _apply_slot_adj(r)
                            target_slot = copy.deepcopy(r)
                            break
                    for r in (status['messager'].get('runs') or []):
                        if not acc or r.get('account') == acc:
                            _apply_slot_adj(r)
                            break
                    return await route.fulfill(json={'ok': True, 'active': True, 'slot': target_slot})
                _apply_slot_adj(messager_data['state'])
                _apply_slot_adj(status['messager'])
                return await route.fulfill(json={'ok': True, 'active': True, 'slot': copy.deepcopy(messager_data['state'])})
            if url.path == '/api/messager/dismiss':
                acc = (body or {}).get('account') if isinstance(body, dict) else None
                if isinstance(messager_data.get('runs'), list):
                    if acc:
                        messager_data['runs'] = [r for r in messager_data['runs'] if r.get('account') != acc]
                    else:
                        messager_data['runs'] = [r for r in messager_data['runs'] if r.get('status') in ('running', 'waiting', 'waiting_checkin', 'paused', 'stopping')]
                    status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
                    status['messager']['active'] = any(r.get('status') in ('running', 'waiting', 'waiting_checkin', 'paused', 'stopping') for r in messager_data['runs'])
                elif not acc or status['messager'].get('account') == acc:
                    messager_data['state'].update(run_id=None, status='idle', pending_delete_count=0, pending_deletes=[], can_continue=False)
                    status['messager'].update(run_id=None, active=False, paused=False, status='idle', pending_delete_count=0, can_continue=False)
                return await route.fulfill(json={'ok': True, 'dismissed': 1, 'active': bool(status['messager'].get('active'))})
            if url.path == '/api/messager/tasks':
                messager_data['tasks'] = copy.deepcopy(body['tasks'])
                used_ids = {t.get('id') for t in messager_data['tasks'] if t.get('id')}
                seq = 1
                for t in messager_data['tasks']:
                    if not t.get('id'):
                        while f'preset-{seq}' in used_ids:
                            seq += 1
                        t['id'] = f'preset-{seq}'
                        used_ids.add(t['id'])
                status['messager']['tasks_summary'] = [
                    {
                        'id': t['id'],
                        'name': t.get('name') or t.get('title') or t.get('chat'),
                        'account': t['account'],
                        'chat': t['chat'],
                        'title': t.get('title', ''),
                        'topic': t.get('topic', ''),
                        'total_count': int(t.get('total_count') or 0),
                        'today_sent': int(messager_data['today_task_counts'].get(t['id']) or 0),
                        'join_checkin': bool(t.get('join_checkin')),
                    }
                    for t in messager_data['tasks']
                ]
                return await route.fulfill(json=messager_data)
            if url.path == '/api/messager/presets/rename':
                pid = body.get('id')
                new_name = str(body.get('name') or '').strip()
                for t in messager_data['tasks']:
                    if t.get('id') == pid:
                        t['name'] = new_name
                for ts in status['messager'].get('tasks_summary', []):
                    if ts.get('id') == pid:
                        ts['name'] = new_name
                return await route.fulfill(json=messager_data)
            if url.path == '/api/messager/reserve':
                pid = body.get('preset_id')
                wid = str(body.get('window_id') or '').strip()
                mode = 'manual' if body.get('action') == 'cancel' else body.get('schedule_mode', 'once')
                target_task = None
                for t in messager_data['tasks']:
                    if t.get('id') == pid:
                        if mode == 'manual' and wid and wid != '__scheme__':
                            for w in (t.get('windows') or []):
                                if wid == '__all__' or w.get('id') == wid:
                                    w['schedule_mode'] = 'manual'
                                    w['daily_enabled'] = False
                                    w['once_enabled'] = False
                                    w.pop('once_anchor_date', None)
                            t['daily_enabled'] = any(w.get('daily_enabled') for w in (t.get('windows') or []))
                            t['once_enabled'] = any(w.get('once_enabled') for w in (t.get('windows') or []))
                        else:
                            if mode == 'manual':
                                prev_r = t.get('reservation') or {}
                                t['reservation'] = {
                                    'enabled': False,
                                    'schedule_mode': 'manual',
                                    'start_time': prev_r.get('start_time', '20:00'),
                                    'end_time': prev_r.get('end_time', '20:30'),
                                    'stop_time': str(prev_r.get('stop_time') or ''),
                                    'weekdays': list(prev_r.get('weekdays') or []),
                                    'random_start': bool(prev_r.get('random_start')),
                                }
                            else:
                                weekdays = [int(d) for d in (body.get('weekdays') or [])] if mode == 'weekly' else []
                                eff_stop = str(body.get('stop_time') if body.get('stop_time') is not None else (t.get('stop_time') or (t.get('reservation') or {}).get('stop_time') or '')).strip()
                                t['stop_time'] = eff_stop
                                t['reservation'] = {
                                    'enabled': True,
                                    'schedule_mode': mode,
                                    'start_time': body['start_time'],
                                    'end_time': body['end_time'],
                                    'stop_time': eff_stop,
                                    'weekdays': weekdays,
                                    'random_start': bool(body.get('random_start')),
                                    **({'once_anchor_date': '2026-12-01'} if mode == 'once' else {}),
                                }
                        target_task = copy.deepcopy(t)
                        break
                res_list = []
                wk_names = {1: '周一', 2: '周二', 3: '周三', 4: '周四', 5: '周五', 6: '周六', 7: '周日'}
                for t in messager_data['tasks']:
                    r = t.get('reservation')
                    if isinstance(r, dict) and r.get('enabled'):
                        days = sorted({int(d) for d in (r.get('weekdays') or []) if 1 <= int(d) <= 7})
                        wk_lbl = '每周' + '、'.join(wk_names[d].replace('周', '') for d in days) if (r.get('schedule_mode') == 'weekly' and days) else ''
                        res_list.append({
                            'kind': 'scheme',
                            'task_id': t['id'],
                            'task_name': t.get('name') or t.get('title') or t.get('chat'),
                            'account': t['account'],
                            'chat': t['chat'],
                            'target_name': t.get('title') or t['chat'],
                            'window_id': '__scheme__',
                            'schedule_mode': r.get('schedule_mode', 'once'),
                            'weekdays': days,
                            'weekday_label': wk_lbl,
                            'random_start': bool(r.get('random_start')),
                            'start_time': r['start_time'],
                            'end_time': r['end_time'],
                            'stop_time': str(r.get('stop_time') or t.get('stop_time') or ''),
                            'count': int(t.get('total_count') or 0),
                            'anchor_date': r.get('once_anchor_date') or '2026-12-01',
                            'seconds_until_start': 3600,
                            'seconds_until_end': 5400,
                            'active_now': False,
                            'expired': False,
                            'estimated_finish_at': '2026-12-01T21:45:00+08:00',
                            'estimated_total_seconds': 2700,
                        })
                    if not t.get('windows_enabled'):
                        continue
                    for w in t.get('windows') or []:
                        sm = w.get('schedule_mode') or ('daily' if w.get('daily_enabled') else ('once' if w.get('once_enabled') else 'manual'))
                        if sm in ('once', 'daily'):
                            res_list.append({
                                'kind': 'window',
                                'task_id': t['id'],
                                'task_name': t.get('name') or t.get('title') or t.get('chat'),
                                'account': t['account'],
                                'chat': t['chat'],
                                'target_name': t.get('title') or t['chat'],
                                'window_id': w.get('id', 'win-1'),
                                'schedule_mode': sm,
                                'start_time': w['start_time'],
                                'end_time': w['end_time'],
                                'count': int(w.get('count') or 0),
                                'min_count': int(w.get('min_count') or 0),
                                'anchor_date': w.get('once_anchor_date') or '2026-12-01',
                                'seconds_until_start': 3600,
                                'seconds_until_end': 7200,
                                'active_now': False,
                                'expired': False,
                                'estimated_finish_at': '2026-12-01T21:30:00+08:00',
                                'estimated_total_seconds': 1800,
                            })
                messager_data['upcoming_reservations'] = res_list
                status['messager']['upcoming_reservations'] = copy.deepcopy(res_list)
                return await route.fulfill(json={**messager_data, 'reserved_task': target_task})
            if url.path == '/api/messager/run_checkin_linked':
                linked = [t for t in messager_data['tasks'] if t.get('join_checkin')]
                return await route.fulfill(status=202, json={'ok': True, 'started': bool(linked), 'queued': len(linked), 'task_ids': [t['id'] for t in linked]})
            if url.path == '/api/messager/probe':
                return await route.fulfill(json={
                    'ok': True,
                    'account': body['account'],
                    'chat': body['chat'],
                    'name': body.get('title') or body['chat'],
                    'topic': body.get('topic') or '',
                    'composer': True,
                    'error': '',
                    'elapsed': 0.85,
                })
            if url.path == '/api/messager/start':
                pid = body.get('preset_id')
                task_obj = copy.deepcopy(next((t for t in messager_data['tasks'] if t.get('id') == pid), None) or body) if pid else copy.deepcopy(body)
                if 'show_browser' in body:
                    task_obj['show_browser'] = bool(body['show_browser'])
                rt = {
                    'run_id': 'run-1',
                    'status': 'waiting',
                    'phase': '本批已发完 · 批间自然休息中（约 120 秒）',
                    'task': copy.deepcopy(task_obj),
                    'sent_count': 1,
                    'total_count': task_obj['total_count'],
                    'next_send_at': '1970-01-01T00:18:40Z',
                    'estimated_finish_at': '1970-01-01T01:00:00Z',
                    'estimated_remaining_seconds': 2400,
                    'stop_reason': '',
                    'risk_error': '',
                    'logs': [{'index': 1, 'time': '2026-12-01T20:00:00+08:00', 'text': (task_obj.get('messages') or [f"语料:{task_obj.get('corpus_file_name','')}"])[0], 'mid': '881', 'ok': True}],
                    'batch_size': int(task_obj.get('batch_size') or 10),
                    'interval_min_seconds': int(task_obj.get('interval_min_seconds') or 5),
                    'interval_max_seconds': int(task_obj.get('interval_max_seconds') or 15),
                    'rest_min_seconds': int(task_obj.get('rest_min_seconds') or 300),
                    'rest_max_seconds': int(task_obj.get('rest_max_seconds') or 600),
                    'delete_after_enabled': bool(task_obj.get('delete_after_enabled')),
                    'delete_after_seconds': int(task_obj.get('delete_after_seconds') or 60),
                    'show_browser': bool(task_obj.get('show_browser', True)),
                    'can_adjust': True,
                    'adjustable_remaining': max(1, int(task_obj['total_count']) - 1),
                    'corpus_file': str(task_obj.get('corpus_file') or ''),
                    'corpus_file_name': str(task_obj.get('corpus_file_name') or ''),
                }
                messager_data.pop('runs', None)
                messager_data['state'] = rt
                status['messager'] = {
                    'run_id': 'run-1', 'active': True, 'paused': False, 'status': 'waiting',
                    'phase': rt['phase'], 'sent_count': 1, 'total_count': task_obj['total_count'],
                    'task_id': task_obj.get('id', ''),
                    'queued_count': 0,
                    'queued_ids': [],
                    'tasks_summary': status['messager'].get('tasks_summary', []),
                    'account': task_obj['account'], 'chat': task_obj['chat'], 'target_name': task_obj.get('title') or task_obj['chat'],
                    'topic': task_obj.get('topic', ''), 'next_send_at': '1970-01-01T00:18:40Z',
                    'estimated_finish_at': '1970-01-01T01:00:00Z',
                    'estimated_remaining_seconds': 2400,
                    'batch_size': rt['batch_size'],
                    'interval_min_seconds': rt['interval_min_seconds'],
                    'interval_max_seconds': rt['interval_max_seconds'],
                    'rest_min_seconds': rt['rest_min_seconds'],
                    'rest_max_seconds': rt['rest_max_seconds'],
                    'delete_after_enabled': rt['delete_after_enabled'],
                    'delete_after_seconds': rt['delete_after_seconds'],
                    'show_browser': rt['show_browser'],
                    'can_adjust': True,
                    'adjustable_remaining': rt['adjustable_remaining'],
                    'corpus_file': rt['corpus_file'],
                    'corpus_file_name': rt['corpus_file_name'],
                }
                return await route.fulfill(status=202, json={'ok': True, 'run_id': 'run-1'})
            if url.path == '/api/messager/pause':
                acc = (body or {}).get('account') if isinstance(body, dict) else None
                if acc and isinstance(messager_data.get('runs'), list):
                    for r in messager_data['runs']:
                        if r.get('account') == acc:
                            r.update(status='paused', next_send_at=None, phase='已暂停发送（保留当前进度与语料队列）')
                    for r in (status['messager'].get('runs') or []):
                        if r.get('account') == acc:
                            r.update(active=True, paused=True, status='paused', next_send_at=None, phase='已暂停发送（保留当前进度与语料队列）')
                    return await route.fulfill(json={'ok': True, 'active': True, 'paused': True, 'status': 'paused'})
                messager_data['state'].update(status='paused', next_send_at=None, phase='已暂停发送（保留当前进度与语料队列）')
                status['messager'].update(active=True, paused=True, status='paused', next_send_at=None, phase='已暂停发送（保留当前进度与语料队列）')
                return await route.fulfill(json={'ok': True, 'active': True, 'paused': True, 'status': 'paused'})
            if url.path == '/api/messager/resume':
                messager_data['state'].update(status='waiting', next_send_at='1970-01-01T00:18:40Z', phase='已恢复发言任务，继续准备发送…')
                status['messager'].update(active=True, paused=False, status='waiting', next_send_at='1970-01-01T00:18:40Z', phase='已恢复发言任务，继续准备发送…')
                return await route.fulfill(json={'ok': True, 'active': True, 'paused': False, 'status': 'waiting'})
            if url.path == '/api/messager/stop':
                if isinstance(messager_data.get('runs'), list):
                    acc = (body or {}).get('account') if isinstance(body, dict) else None
                    for r in messager_data['runs']:
                        if not acc or r.get('account') == acc:
                            r.update(status='stopped', next_send_at=None, phase='已手动停止')
                    status['messager']['runs'] = copy.deepcopy(messager_data['runs'])
                    active_accs = [r['account'] for r in messager_data['runs'] if r.get('status') in ('running', 'waiting', 'waiting_checkin', 'paused', 'stopping')]
                    status['messager'].update(
                        active=bool(active_accs),
                        active_count=len(active_accs),
                        active_accounts=active_accs,
                    )
                    if not active_accs:
                        messager_data['state']['status'] = 'stopped'
                        status['messager'].update(status='stopped', paused=False)
                    return await route.fulfill(json={'ok': True, 'active': bool(active_accs), 'status': 'stopped'})
                cur_sent = int(messager_data['state'].get('sent_count') or 0)
                cur_total = int(messager_data['state'].get('total_count') or 0)
                rem_left = max(0, cur_total - cur_sent)
                messager_data['state'].update(
                    status='stopped',
                    next_send_at=None,
                    phase=f'已手动停止（已完成 {cur_sent} / {cur_total} 条）',
                    stop_reason='已手动停止',
                    can_continue=rem_left > 0,
                    remaining_count=rem_left,
                    pending_delete_count=2,
                    pending_deletes=[
                        {'id': 'd1', 'mid': '881', 'text': 'test1'},
                        {'id': 'd2', 'mid': '882', 'text': 'test2'},
                    ],
                )
                status['messager'].update(
                    active=False, paused=False, status='stopped', next_send_at=None,
                    can_continue=rem_left > 0, remaining_count=rem_left,
                    phase=messager_data['state']['phase'], pending_delete_count=2,
                )
                return await route.fulfill(json={'ok': True, 'active': False, 'status': 'stopped'})
            if url.path == '/api/messager/continue':
                messager_data['state'].update(
                    run_id='run-cont-1',
                    status='waiting',
                    sent_count=2,
                    total_count=270,
                    can_continue=False,
                    remaining_count=0,
                    next_send_at='1970-01-01T00:18:40Z',
                    phase='断点续发（从第 2 / 270 条继续，剩余 269 条）',
                    pending_delete_count=2,
                )
                status['messager'].update(
                    run_id='run-cont-1', active=True, paused=False, status='waiting',
                    sent_count=2, total_count=270, can_continue=False, remaining_count=0,
                    next_send_at='1970-01-01T00:18:40Z',
                    phase='断点续发（从第 2 / 270 条继续，剩余 269 条）', pending_delete_count=2,
                )
                return await route.fulfill(status=202, json={'ok': True, 'run_id': 'run-cont-1'})
            if url.path == '/api/messager/cleanup':
                cur_status = messager_data['state'].get('status')
                has_unfinished = (
                    0 < int(messager_data['state'].get('sent_count') or 0) < int(messager_data['state'].get('total_count') or 0)
                    and cur_status in ('stopped', 'failed', 'interrupted', 'halted_risk')
                )
                next_status = cur_status if has_unfinished else 'completed'
                messager_data['state'].update(
                    status=next_status, deleted_count=2, pending_delete_count=0, pending_deletes=[],
                    can_continue=has_unfinished,
                    phase='待删消息清理完成：已安全删除 2 条（可继续发送剩余）' if has_unfinished else '待删消息清理完成：已安全删除 2 条',
                )
                status['messager'].update(
                    active=False, paused=False, status=next_status, deleted_count=2, pending_delete_count=0,
                    can_continue=has_unfinished,
                    phase=messager_data['state']['phase'],
                )
                return await route.fulfill(status=202, json={'ok': True, 'run_id': 'cleanup-1'})
            if url.path == '/api/messager/clear_deletes':
                messager_data['state'].update(pending_delete_count=0, pending_deletes=[])
                status['messager'].update(pending_delete_count=0)
                return await route.fulfill(json=messager_data)
            if url.path == '/api/messager/auth/import':
                auth_obj = messager_data['auth']
                if not any(x.get('jti') == 'demo_2' for x in auth_obj['licenses']):
                    auth_obj['licenses'].append({
                        'jti': 'demo_2', 'kid': 'k1', 'uids': ['722222222'],
                        'iat': 1765000000, 'nbf': 0, 'exp': 0, 'permanent': True,
                        'expires_label': '永久有效', 'note': '新增示例授权', 'status': 'active',
                    })
                    auth_obj['license_count'] = len(auth_obj['licenses'])
                if auth_obj['accounts'].get('示例账号乙', {}).get('uid') == '722222222':
                    auth_obj['accounts']['示例账号乙'].update(authorized=True, status='active', jti='demo_2', expires_label='永久有效', permanent=True)
                    auth_obj['authorized_count'] = 2
                return await route.fulfill(json={'ok': True, 'imported_count': 1, 'rejected': [], 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/messager/auth/remove':
                jti = str((body or {}).get('jti') or '')
                auth_obj = messager_data['auth']
                auth_obj['licenses'] = [x for x in auth_obj['licenses'] if x.get('jti') != jti]
                auth_obj['license_count'] = len(auth_obj['licenses'])
                if jti == 'demo_2' and auth_obj['accounts'].get('示例账号乙', {}).get('uid') == '722222222':
                    auth_obj['accounts']['示例账号乙'].update(authorized=False, status='unauthorized', jti='', expires_label='未获授权', permanent=False)
                    auth_obj['authorized_count'] = sum(1 for v in auth_obj['accounts'].values() if v.get('authorized'))
                return await route.fulfill(json={'ok': True, 'removed': True, 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/messager/auth/sync':
                auth_obj = messager_data['auth']
                auth_obj['revocation']['seq'] = 2
                return await route.fulfill(json={'ok': True, 'sync': {'ok': True, 'updated': True, 'seq': 2}, 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/messager/auth/detect_uid':
                acc = str((body or {}).get('account') or '示例账号乙')
                auth_obj = messager_data['auth']
                has_lic2 = any(x.get('jti') == 'demo_2' for x in auth_obj['licenses'])
                auth_obj['accounts'][acc] = {
                    'account': acc, 'uid': '722222222', 'uid_known': True, 'uid_source': 'test',
                    'authorized': has_lic2, 'status': 'active' if has_lic2 else 'unauthorized',
                    'jti': 'demo_2' if has_lic2 else '', 'expires_at': 0,
                    'expires_label': '永久有效' if has_lic2 else '未获授权', 'permanent': has_lic2, 'note': '', 'reason': '',
                }
                auth_obj['known_uid_count'] = 2
                auth_obj['authorized_count'] = sum(1 for v in auth_obj['accounts'].values() if v.get('authorized'))
                return await route.fulfill(json={'ok': True, 'uid': '722222222', 'auth': copy.deepcopy(auth_obj)})
            if url.path == '/api/remote-access':
                if isinstance(body, dict) and 'public_url' in body:
                    raw_pub = str(body.get('public_url') or '').strip()
                    if raw_pub and not raw_pub.rstrip('/').endswith('/m'):
                        raw_pub = raw_pub.rstrip('/') + '/m'
                    remote_state['public_url'] = raw_pub
                def_rst = bool(remote_state.get('deferred_restart'))
                return await route.fulfill(json={
                    'ok': True,
                    'gui_host': (body or {}).get('host') or '0.0.0.0',
                    'gui_port': 8577,
                    'gui_public_url': remote_state['public_url'],
                    'token_configured': True,
                    'generated_token': 'demo-auto-tok' if (body or {}).get('generate_token', True) else '',
                    'restarting': False,
                    'deferred_restart': def_rst,
                    'message': '远程监听配置已保存；当前有任务正在运行，未自动重启，待任务空闲或手动重启控制台后生效' if def_rst else '',
                    'can_self_restart': False,
                })
            raise AssertionError('Unexpected POST: ' + url.path)

        if url.path == '/api/config':
            return await route.fulfill(json={**cfg, '_revision': 'fixture'})
        if url.path == '/api/status':
            return await route.fulfill(json=status)
        if url.path == '/api/messager':
            return await route.fulfill(json=messager_data)
        if url.path == '/api/messager/auth':
            return await route.fulfill(json={'ok': True, 'auth': copy.deepcopy(messager_data['auth'])})
        if url.path == '/api/dialogs':
            return await route.fulfill(json={
                'ok': True,
                'dialogs': [
                    {'id': '-201', 'title': '匿名论坛群', 'type': '论坛群 · 含话题', 'is_forum': True},
                    {'id': '-101', 'title': '日常交流群', 'type': '群组/频道', 'is_forum': False},
                ],
                'folders': [],
                'cached': True,
            })
        if url.path == '/api/topics':
            return await route.fulfill(json={
                'ok': True,
                'is_forum': query.get('chat') == ['-201'],
                'topics': [{'id': '31', 'title': '水群区'}, {'id': '32', 'title': '技术区'}] if query.get('chat') == ['-201'] else [],
            })
        if url.path == '/api/remote-info':
            sug = (['http://192.168.10.25:8577/m', 'http://127.0.0.1:8577/m']
                   if not remote_state['public_url']
                   else [remote_state['public_url'], 'http://192.168.10.25:8577/m', 'http://127.0.0.1:8577/m'])
            return await route.fulfill(json={
                'ok': True,
                'host': '127.0.0.1',
                'port': 8577,
                'is_loopback': True,
                'token_required': False,
                'lan_ips': ['192.168.10.25'],
                'only_private_lan_ips': True,
                'public_url': remote_state['public_url'],
                'suggested_urls': sug,
            })
        if url.path == '/api/remote-info/public-ip':
            return await route.fulfill(json={
                'ok': True,
                'ip': '203.0.113.10',
                'mobile_url': 'http://203.0.113.10:8577/m',
                'source': 'test',
            })
        raise AssertionError('Unexpected GET: ' + url.path)

    async with async_playwright() as p:
        browser = await p.chromium.launch(**({} if Path(p.chromium.executable_path).is_file() else ({'channel': 'msedge'} if sys.platform == 'win32' else {})), headless=True)
        page = await browser.new_page(viewport={'width': 1440, 'height': 1020})
        page.on('pageerror', lambda e: errors.append(str(e)))
        await page.route('**/api/**', intercept)
        await page.goto(BASE_URL + '/#messager')
        await page.get_by_role('heading', name='群聊定量发言', exact=True).wait_for()

        # Verify daily_limit input is completely removed and base batch-rest fields are always visible
        assert await page.locator('#messager-daily-limit').count() == 0
        assert await page.locator('#messager-rest-min').is_visible()

        # Select from chooser (forum chat + required topic) and run read-only target precheck
        await page.get_by_role('button', name='从会话列表选择', exact=True).click()
        await page.get_by_role('button', name='选择话题', exact=True).click()
        await page.get_by_role('combobox', name='发言目标话题', exact=True).select_option('31')
        await page.get_by_role('button', name='只读检查此群', exact=True).click()
        await page.get_by_text('只读检查通过', exact=False).wait_for()

        # Verify presets panel sits ABOVE .automation-grid and higher limits + 600 corpus generation work cleanly
        presets_box = await page.locator('#messager-presets-panel').bounding_box()
        grid_box = await page.locator('.automation-grid').bounding_box()
        assert presets_box and grid_box and presets_box['y'] < grid_box['y'], (presets_box, grid_box)

        await page.locator('#messager-total').fill('1200')
        await page.locator('#messager-messages').fill('1111111111111111111')
        await page.get_by_role('button', name='生成语料', exact=True).click()
        gen_text = await page.locator('#messager-messages').input_value()
        gen_lines = [line.strip() for line in gen_text.splitlines() if line.strip()]
        assert len(gen_lines) == 1200 and all(len(re.findall(r'[\u4e00-\u9fff]', line)) >= 6 for line in gen_lines), len(gen_lines)
        assert '1111111111111111111' not in gen_lines
        assert await page.locator('input[name="messager-order"][value="random"]').is_checked()
        await page.locator('#messager-corpus-category').select_option('meme')
        await page.get_by_role('button', name='换一批', exact=True).click()
        refreshed_lines = [line.strip() for line in (await page.locator('#messager-messages').input_value()).splitlines() if line.strip()]
        assert len(refreshed_lines) == 1200 and len(set(refreshed_lines)) == 1200
        assert len(set(gen_lines) & set(refreshed_lines)) < 250, '换一批应尽量优先替换为不重复新语料'

        # Test smart splitting a coherent paragraph via 长文拆句
        await page.locator('#messager-messages').fill('昨晚下班顺路买了点水果回家。店里的橙子切开特别多汁甜脆，挑对摊位果然不踩雷！明天打算再多买两斤带去办公室分给同事尝尝。')
        await page.get_by_role('button', name='长文拆句', exact=True).click()
        split_text = await page.locator('#messager-messages').input_value()
        split_lines = [line.strip() for line in split_text.splitlines() if line.strip()]
        assert len(split_lines) >= 3, split_lines
        assert await page.locator('input[name="messager-order"][value="sequential"]').is_checked()

        # Verify clear corpus button wipes textarea and recalculates count cleanly
        await page.locator('#messager-messages').fill('早上好各位\n\n早上好各位\n今天天气不错\n祝大家顺顺利利')
        assert await page.locator('#messager-corpus-count').text_content() == '4'
        assert await page.locator('#messager-corpus-unique').text_content() == '3'
        await page.get_by_role('button', name='去重清理', exact=True).click()
        assert await page.locator('#messager-corpus-count').text_content() == '3'
        await page.get_by_role('button', name='清空', exact=True).click()
        assert await page.locator('#messager-corpus-count').text_content() == '0'
        await page.locator('#messager-messages').fill('早上好各位\n今天天气不错\n祝大家顺顺利利')
        assert await page.locator('#messager-corpus-count').text_content() == '3'

        # Verify >2000 target triggers low-corpus repeat warning and 1-click expansion to 2048 unique lines
        await page.locator('#messager-total').fill('2048')
        await page.locator('#messager-messages').fill('\n'.join(f'示例第{i}条日常群聊发言内容' for i in range(1, 11)))
        await page.get_by_text('平均每条约重复', exact=False).wait_for()
        await page.get_by_role('button', name='补齐不重复语料至 2048 条', exact=True).click()
        assert await page.locator('#messager-corpus-count').text_content() == '2048'
        assert await page.locator('#messager-corpus-unique').text_content() == '2048'
        await page.get_by_role('button', name='换一批', exact=True).click()
        assert await page.locator('#messager-corpus-count').text_content() == '2048'

        # Trigger below-3s risk block
        await page.locator('#messager-interval-min').fill('1')
        await page.get_by_text('最低 3 秒', exact=False).wait_for()
        assert await page.get_by_role('button', name='立即启动发送', exact=True).is_disabled()

        # Verify polling does not wipe draft input
        await page.wait_for_timeout(1500)
        assert await page.locator('#messager-interval-min').input_value() == '1'

        # Apply fast sentence preset (5-15s), set total_count = 250, apply rest preset (5-10 min)
        await page.get_by_role('button', name='5–15 秒', exact=True).click()
        assert await page.locator('#messager-interval-min').input_value() == '5'
        await page.locator('#messager-total').fill('250')
        await page.get_by_role('button', name='5–10 分钟', exact=True).click()
        assert await page.locator('#messager-rest-min').input_value() == '300'
        assert await page.get_by_text('节奏与官方风控校验通过', exact=True).is_visible()

        # Enable optional daily/time-window block and add a second time window
        await page.locator('#messager-windows-enabled').check()
        await page.locator('#messager-win-start-0').fill('08:40')
        await page.locator('#messager-win-end-0').fill('10:00')
        await page.get_by_text('至少间隔 30 分钟', exact=False).wait_for()
        assert await page.get_by_role('button', name='立即启动发送', exact=True).is_disabled()

        # Pick safe evening window 20:00 - 22:00 via custom picker
        await page.get_by_role('button', name='选择时间段 1 开始时间（HH:MM）', exact=True).click()
        await page.locator('[data-action="pick-hour"][data-hour="20"]').click()
        await page.locator('[data-action="pick-minute"][data-minute="00"]').click()
        await page.locator('[data-action="close-picker"]').click()
        await page.locator('#messager-win-end-0').fill('22:00')
        await page.locator('#messager-win-count-0').fill('150')

        # Add second time window: verify dynamic label & >300 auto-raises total_count cleanly, then manual total lower triggers sync test
        await page.locator('#messager-windows-list').get_by_text('本时段条数（1–5000）', exact=False).first.wait_for()
        await page.get_by_role('button', name='+ 添加时间段', exact=True).click()
        await page.locator('#messager-win-start-1').wait_for()
        await page.locator('#messager-win-start-1').fill('12:00')
        await page.locator('#messager-win-end-1').fill('14:00')
        await page.locator('#messager-win-count-1').fill('450')
        assert await page.locator('#messager-total').input_value() == '600'
        await page.get_by_text('节奏与官方风控校验通过', exact=True).wait_for()

        await page.locator('#messager-win-count-1').fill('120')
        await page.locator('#messager-total').fill('200')
        await page.get_by_text('不能超过按分批间隔定量发送的计划总条数', exact=False).wait_for()
        await page.get_by_role('button', name='总条数同步为时段合计', exact=True).click()
        assert await page.locator('#messager-total').input_value() == '270'

        # Verify min_count (不少于 X 条) validation & recovery on sub-window 0
        await page.locator('#messager-win-min-count-0').fill('200')
        await page.get_by_text('不能少于其数量条件', exact=False).wait_for()
        await page.locator('#messager-win-min-count-0').fill('100')
        await page.get_by_text('节奏与官方风控校验通过', exact=True).wait_for()
        await page.locator('.messager-window-card').nth(0).get_by_role('checkbox', name='每日自动触发').check()
        await page.locator('.messager-window-card').nth(1).get_by_role('checkbox', name='每日自动触发').check()
        assert await page.get_by_text('节奏与官方风控校验通过', exact=True).is_visible()

        # Enable safe delayed auto-delete and scheme-level stop_time, and join check-in tasks
        await page.locator('#messager-delete-enabled').check()
        assert await page.locator('#messager-delete-seconds').is_visible()
        await page.locator('.messager-delete-box').get_by_role('button', name='1 分钟', exact=True).click()
        assert await page.locator('#messager-delete-seconds').input_value() == '60'
        await page.locator('#messager-stop-enabled').check()
        await page.locator('#messager-stop-time').wait_for(state='visible')
        await page.locator('.messager-stop-box').get_by_role('button', name='23:30', exact=True).click()
        assert await page.locator('#messager-stop-time').input_value() == '23:30'
        await page.locator('#messager-join-checkin').check()

        # Auto-name, save daily multi-window preset, rename/reserve/cancel, toggle daily auto off/on, duplicate, and verify overview linked card + default load
        await page.get_by_role('button', name='自动命名', exact=True).click()
        auto_name_val = await page.locator('#messager-name').input_value()
        assert '匿名论坛群' in auto_name_val and '水群区' in auto_name_val and '20:00-22:00' in auto_name_val, auto_name_val
        await page.locator('#messager-name').fill('晚间水群方案')
        await page.get_by_role('button', name='保存为常用预设', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='晚间水群方案').wait_for()
        await page.locator('.messager-preset-card').filter(has_text='2 个特定时段').wait_for()
        await page.locator('.messager-preset-card').first.locator('.messager-eta-line').get_by_text('预计', exact=False).wait_for()
        await page.locator('.messager-preset-card').first.get_by_role('button', name='关闭每日定时', exact=True).click()
        await page.locator('.messager-preset-card').first.get_by_role('button', name='开启每日定时', exact=True).wait_for()
        await page.locator('.messager-preset-card').first.get_by_role('button', name='开启每日定时', exact=True).click()
        await page.locator('.messager-preset-card').first.get_by_role('button', name='关闭每日定时', exact=True).wait_for()

        # Verify rename modal & decoupled weekly scheme reservation modal + live ETA & sub-windows untouched
        await page.locator('.messager-preset-card').first.get_by_role('button', name='改名', exact=True).click()
        await page.locator('#rename-preset-input').fill('晚间水群方案V2')
        await page.get_by_role('button', name='保存名称', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='晚间水群方案V2').wait_for()
        await page.locator('.messager-preset-card').first.get_by_role('button', name='改名', exact=True).click()
        await page.locator('#rename-preset-input').fill('晚间水群方案')
        await page.get_by_role('button', name='保存名称', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='晚间水群方案').wait_for()

        await page.get_by_role('button', name='预约发言任务', exact=True).click()
        assert await page.locator('#reserve-count').count() == 0
        assert await page.locator('#reserve-stop-enabled').count() == 0
        assert await page.locator('#reserve-stop-time').count() == 0
        await page.locator('#messager-reserve-form').get_by_text('方案最晚停止时间（只读）', exact=False).wait_for()
        await page.locator('#messager-reserve-form .evidence-block').get_by_text('23:30', exact=False).wait_for()
        await page.locator('#reserve-preset-meta').get_by_text('270 条', exact=False).wait_for()
        await page.locator('#reserve-preset-meta').get_by_text('预计', exact=False).wait_for()
        await page.locator('#reserve-start-time').fill('21:00')
        await page.locator('#reserve-end-time').fill('21:30')
        await page.locator('#messager-reserve-form input[name="schedule_mode"][value="weekly"]').check()
        await page.locator('#reserve-weekdays-wrap').wait_for(state='visible')
        for cb in await page.locator('#reserve-weekdays-wrap input[name="weekdays"]').all():
            await cb.uncheck()
        await page.locator('#reserve-weekdays-wrap input[name="weekdays"][value="3"]').check()
        await page.locator('#reserve-weekdays-wrap input[name="weekdays"][value="5"]').check()
        async with page.expect_response('**/api/messager/reserve'):
            await page.get_by_role('button', name='确认预约', exact=True).click()
        last_reserve = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/reserve']))
        assert 'count' not in last_reserve and 'stop_time' not in last_reserve and last_reserve['schedule_mode'] == 'weekly' and last_reserve['weekdays'] == [3, 5], last_reserve
        await page.locator('#messager-reservations-bar').wait_for(state='visible')
        await page.locator('#messager-reservations-bar').get_by_text('每周三、五', exact=False).wait_for()
        await page.locator('#messager-reservations-bar').get_by_text('21:00–21:30', exact=False).wait_for()
        await page.locator('#messager-reservations-bar').get_by_text('23:30 停止', exact=False).wait_for()
        await page.locator('.messager-preset-card').filter(has_text='23:30 停止').wait_for()
        await page.locator('.messager-res-item').filter(has_text='21:00–21:30').get_by_text('完成', exact=False).wait_for()
        # Sub-windows must remain completely untouched after setting whole-scheme reservation
        assert await page.locator('#messager-win-start-0').input_value() == '20:00'
        assert await page.locator('#messager-win-start-1').input_value() == '12:00'
        assert await page.locator('#messager-win-min-count-0').input_value() == '100'
        await page.locator('.messager-res-item').filter(has_text='21:00–21:30').get_by_role('button', name='取消预约', exact=True).click()
        await page.locator('.messager-res-item').filter(has_text='21:00–21:30').wait_for(state='hidden')

        await page.locator('.messager-preset-card').first.get_by_role('button', name='复制', exact=True).click()
        await page.locator('.messager-preset-card').filter(has_text='晚间水群方案（副本）').wait_for()

        # Verify default preset loads automatically on page reload & delete confirmation works
        await page.reload()
        await page.get_by_role('heading', name='群聊定量发言', exact=True).wait_for()
        assert await page.locator('#messager-name').input_value() == '晚间水群方案（副本）'
        dup_card = page.locator('.messager-preset-card').filter(has_text='晚间水群方案（副本）')
        await dup_card.get_by_role('button', name='删除', exact=True).click()
        await page.get_by_role('heading', name='删除发言方案？', exact=True).wait_for()
        await page.get_by_role('button', name='取消保留', exact=True).click()
        await dup_card.wait_for()
        await dup_card.get_by_role('button', name='删除', exact=True).click()
        await page.get_by_role('button', name='确认删除', exact=True).click()
        await dup_card.wait_for(state='detached')

        await page.get_by_role('button', name='签到工作台', exact=True).click()
        await page.locator('.messager-checkin-surface').get_by_text('晚间水群方案', exact=False).first.wait_for()
        await page.locator('.messager-checkin-surface').get_by_role('button', name='编辑方案', exact=True).last.click()
        await page.get_by_role('heading', name='群聊定量发言', exact=True).wait_for()
        assert await page.locator('#messager-name').input_value() == '晚间水群方案'
        assert await page.locator('#messager-dirty-tag').is_hidden()
        await page.locator('#messager-total').fill('280')
        await page.locator('#messager-dirty-tag').wait_for(state='visible')
        await page.locator('#messager-total').fill('270')
        assert await page.locator('#messager-dirty-tag').is_hidden()

        await page.evaluate('document.querySelector("#notifications").replaceChildren()')
        await page.screenshot(path=str(OUT / 'messager-desktop.png'), full_page=True)

        # Start -> Pause -> Resume -> Stop -> Pending delete manual cleanup lifecycle
        await page.get_by_role('button', name='立即启动发送', exact=True).click()
        await page.get_by_role('heading', name='确认启动群聊定量发言？', exact=True).wait_for()
        await page.locator('#modal .plan-list').get_by_text('预计完成', exact=False).first.wait_for()
        async with page.expect_response('**/api/messager/start'):
            await page.get_by_role('button', name='确认启动', exact=True).click()
        start_post = next(p['body'] for p in posts if p['path'] == '/api/messager/start')
        started_task = next(t for t in messager_data['tasks'] if t['id'] == start_post['preset_id']) if 'preset_id' in start_post else start_post
        assert started_task['delete_after_enabled'] is True and started_task['delete_after_seconds'] == 60, (start_post, started_task)
        await page.locator('#messager-runtime-card').wait_for(state='visible')
        await page.get_by_text('距离下次动作：约 2 分', exact=False).wait_for()
        await page.locator('#messager-runtime-card .messager-eta-badge').wait_for(state='visible')

        await main_action(page, '暂停发言')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已暂停').wait_for()
        # Verify inline pause adjustment box & poll-focus preservation
        adjust_box = page.locator('#messager-runtime-card .messager-adjust-box')
        await adjust_box.wait_for(state='visible')
        await adjust_box.get_by_role('button', name='剩余条数加 5', exact=True).click()
        rem_inp = adjust_box.locator('[data-adjust-field="remaining_count"]')
        assert await rem_inp.input_value() == '274'
        await rem_inp.focus()
        await rem_inp.fill('280')
        await adjust_box.locator('[data-adjust-field="batch_size"]').fill('12')
        await adjust_box.locator('[data-adjust-field="stop_time"]').fill('23:45')
        await rem_inp.focus()
        async with page.expect_response('**/api/status'):
            pass
        assert await rem_inp.input_value() == '280'
        assert await page.evaluate("document.activeElement?.dataset?.adjustField") == 'remaining_count'
        async with page.expect_response('**/api/messager/adjust'):
            await adjust_box.get_by_role('button', name='应用调整', exact=True).click()
        adj_post1 = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/adjust']))
        assert adj_post1['remaining_count'] == 280 and adj_post1['batch_size'] == 12 and adj_post1['stop_time'] == '23:45' and adj_post1['resume'] is False, adj_post1
        await page.locator('#messager-runtime-card .messager-progress-num').get_by_text('1 / 281', exact=False).wait_for()
        await adjust_box.locator('[data-adjust-field="remaining_count"]').fill('269')
        await page.screenshot(path=str(OUT / 'paused-adjust.png'))
        async with page.expect_response('**/api/messager/adjust'):
            await adjust_box.get_by_role('button', name='保存并继续', exact=True).click()
        adj_post2 = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/adjust']))
        assert adj_post2['remaining_count'] == 269 and adj_post2['resume'] is True, adj_post2
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='批间休息等待中').wait_for()

        await main_action(page, '停止发言任务')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已手动停止').wait_for()
        await page.get_by_role('button', name='继续发送剩余 269 条', exact=True).click()
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='批间休息等待中').wait_for()
        assert any(p['path'] == '/api/messager/continue' for p in posts)
        await main_action(page, '停止发言任务')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已手动停止').wait_for()
        await page.get_by_role('button', name='立即清理待删消息（2 条）', exact=True).click()
        await page.locator('#messager-runtime-card').get_by_text('已删 2', exact=False).wait_for()
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已手动停止').wait_for()
        await page.get_by_role('button', name='继续发送剩余 268 条', exact=True).wait_for()
        assert any(p['path'] == '/api/messager/cleanup' for p in posts)

        # Verify Pause / Resume / Stop / Continue directly on Overview Workbench linked messager row across live polls
        await page.get_by_role('button', name='签到工作台', exact=True).click()
        linked_surface = page.locator('.messager-checkin-surface')
        await linked_surface.locator('.status-badge').filter(has_text='待续发').wait_for()
        await linked_surface.get_by_role('button', name='继续剩余 268 条', exact=True).click()
        await linked_surface.locator('.status-badge').filter(has_text='正在发送').wait_for()
        status['messager']['estimated_remaining_seconds'] = 2390
        status['messager']['phase'] = '等待下一句（约 5 秒）'
        async with page.expect_response('**/api/status'):
            pass
        pause_count_before = sum(1 for p in posts if p['path'] == '/api/messager/pause')
        await linked_surface.get_by_role('button', name='暂停', exact=True).click()
        await linked_surface.locator('.status-badge').filter(has_text='已暂停').wait_for()
        assert sum(1 for p in posts if p['path'] == '/api/messager/pause') == pause_count_before + 1
        await linked_surface.get_by_role('button', name='继续', exact=True).click()
        await linked_surface.locator('.status-badge').filter(has_text='正在发送').wait_for()
        await linked_surface.get_by_role('button', name='停止', exact=True).click()
        await linked_surface.locator('.status-badge').filter(has_text='待续发').wait_for()
        await page.get_by_role('button', name='群聊发言', exact=True).click()
        await page.locator('#messager-runtime-card').wait_for(state='visible')

        # Simulate halted_risk state update via status poll
        messager_data['state'].update(status='halted_risk', risk_error='检测到慢速模式限制', phase='风控/异常熔断已停止')
        status['messager'].update(run_id='run-risk', active=False, paused=False, status='halted_risk', risk_error='检测到慢速模式限制')
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='触发风控/限制熔断').wait_for(timeout=6000)

        await page.evaluate('document.querySelector("#notifications").replaceChildren()')
        for width in (1024, 390, 320):
            await page.set_viewport_size({'width': width, 'height': 950})
            await page.wait_for_timeout(80)
            bounds = await page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('main button,.sidebar button')].filter(el=>el.getBoundingClientRect().width && el.getBoundingClientRect().right>innerWidth+1).length})''')
            assert bounds['scroll'] <= width + 1 and bounds['buttons'] == 0, bounds
        await page.screenshot(path=str(OUT / 'messager-mobile.png'), full_page=True)

        await page.set_viewport_size({'width': 1440, 'height': 1020})
        await page.get_by_role('button', name='夜间模式', exact=True).click()
        assert await page.evaluate('document.documentElement.dataset.theme') == 'dark'
        await page.screenshot(path=str(OUT / 'messager-dark.png'), full_page=True)
        await page.get_by_role('button', name='签到工作台', exact=True).click()
        await page.locator('.messager-checkin-surface').wait_for()
        for width in (1024, 390, 320):
            await page.set_viewport_size({'width': width, 'height': 950})
            await page.wait_for_timeout(80)
            bounds = await page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('main button,.sidebar button')].filter(el=>el.getBoundingClientRect().width && el.getBoundingClientRect().right>innerWidth+1).length})''')
            assert bounds['scroll'] <= width + 1 and bounds['buttons'] == 0, bounds

        # Verify multi-account parallel UI cards, per-account pause payload, global stop, and 320px responsiveness
        await page.set_viewport_size({'width': 1440, 'height': 1020})
        multi_runs = [
            {
                'run_id': 'r-a', 'account': '示例账号甲', 'status': 'running', 'active': True, 'paused': False,
                'phase': '正在发送下一条…', 'sent_count': 2, 'total_count': 10, 'deleted_count': 0,
                'target_name': '日常交流群', 'chat': '-101', 'logs': [],
            },
            {
                'run_id': 'r-b', 'account': '示例账号乙', 'status': 'waiting', 'active': True, 'paused': False,
                'phase': '批间自然休息中', 'sent_count': 3, 'total_count': 15, 'deleted_count': 0,
                'target_name': '扩展沟通群', 'chat': '-201', 'logs': [],
            },
        ]
        messager_data['runs'] = copy.deepcopy(multi_runs)
        status['messager'].update(active=True, active_count=2, active_accounts=['示例账号甲', '示例账号乙'], runs=copy.deepcopy(multi_runs))
        await page.get_by_role('button', name='群聊发言', exact=True).click()
        await page.locator('.messager-multi-head').wait_for(state='visible')
        await page.locator('.messager-runtime-slot[data-run-account="示例账号甲"]').wait_for(state='visible')
        await page.locator('.messager-runtime-slot[data-run-account="示例账号乙"]').wait_for(state='visible')
        await page.locator('.messager-runtime-slot[data-run-account="示例账号甲"]').get_by_role('button', name='暂停', exact=True).click()
        await page.locator('.messager-runtime-slot[data-run-account="示例账号甲"] .status-badge').filter(has_text='已暂停').wait_for()
        assert posts[-1]['path'] == '/api/messager/pause' and posts[-1]['body'].get('account') == '示例账号甲', posts[-1]
        for width in (390, 320):
            await page.set_viewport_size({'width': width, 'height': 950})
            await page.wait_for_timeout(80)
            bounds = await page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('main button,.sidebar button')].filter(el=>el.getBoundingClientRect().width && el.getBoundingClientRect().right>innerWidth+1).length})''')
            assert bounds['scroll'] <= width + 1 and bounds['buttons'] == 0, bounds
        await page.locator('.messager-multi-head').get_by_role('button', name='全部停止', exact=True).click()
        await page.locator('.messager-runtime-slot[data-run-account="示例账号乙"] .status-badge').filter(has_text='已手动停止').wait_for()
        assert posts[-1]['path'] == '/api/messager/stop' and posts[-1]['body'] == {}, posts[-1]

        # Test multi-account paused slot adjustment, dismiss single slot, and dismiss all finished slots
        messager_data['runs'][0].update(status='paused', active=True, paused=True, can_adjust=True, adjustable_remaining=8, sent_count=2, total_count=10)
        status['messager']['runs'][0].update(status='paused', active=True, paused=True, can_adjust=True, adjustable_remaining=8, sent_count=2, total_count=10)
        status['messager'].update(active=True, active_count=1, active_accounts=['示例账号甲'])
        slot_a = page.locator('.messager-runtime-slot[data-run-account="示例账号甲"]')
        await slot_a.locator('.messager-adjust-box').wait_for(state='visible', timeout=6000)
        await slot_a.locator('[data-adjust-field="remaining_count"]').fill('12')
        async with page.expect_response('**/api/messager/adjust'):
            await slot_a.locator('.messager-adjust-box').get_by_role('button', name='应用调整', exact=True).click()
        multi_adj = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/adjust']))
        assert multi_adj['account'] == '示例账号甲' and multi_adj['remaining_count'] == 12, multi_adj
        # Dismiss finished slot B cleanly and assert it does not reappear on subsequent polls
        slot_b = page.locator('.messager-runtime-slot[data-run-account="示例账号乙"]')
        await slot_b.get_by_role('button', name='关闭', exact=True).click()
        await slot_b.wait_for(state='detached')
        async with page.expect_response('**/api/status'):
            pass
        assert await slot_b.count() == 0
        await main_action(page, '停止发言任务')
        messager_data['runs'] = [{'run_id': 'r-a', 'account': '示例账号甲', 'status': 'stopped', 'sent_count': 2, 'total_count': 14, 'target_name': '日常交流群', 'chat': '-101', 'logs': []}]
        status['messager'].update(active=False, active_count=0, active_accounts=[], runs=copy.deepcopy(messager_data['runs']))
        await page.locator('#messager-runtime-card .status-badge').filter(has_text='已手动停止').wait_for(timeout=6000)
        await page.locator('#messager-runtime-card').get_by_role('button', name='关闭', exact=True).click()
        await page.locator('#messager-runtime-card').wait_for(state='hidden')

        # Test multi-corpus TXT library upload (>5000 lines), switch, rename, and revert to manual
        big_txt = '\n'.join(f'大规模测试短句{i:05d}' for i in range(1, 6006)).encode('utf-8')
        small_txt = '\n'.join(f'备用精选短句{i:03d}' for i in range(1, 41)).encode('utf-8')
        await page.locator('#messager-corpus-files-input').set_input_files([
            {'name': 'pack_alpha_6000.txt', 'mimeType': 'text/plain', 'buffer': big_txt},
            {'name': 'pack_beta.txt', 'mimeType': 'text/plain', 'buffer': small_txt},
        ])
        await page.locator('.messager-corpus-file-card').wait_for(state='visible')
        await page.locator('.messager-corpus-file-card').get_by_text('6,005 条', exact=True).wait_for()
        assert await page.locator('#messager-messages').count() == 0
        await page.locator('#messager-corpus-file').select_option('cf_2')
        await page.locator('.messager-corpus-file-card').get_by_text('40 条', exact=True).wait_for()
        await page.locator('.messager-corpus-file-card').get_by_role('button', name='改名', exact=True).click()
        await page.locator('#rename-corpus-input').fill('备用精选新名称')
        await page.locator('#messager-corpus-rename-form').get_by_role('button', name='保存名称', exact=True).click()
        await page.locator('.messager-corpus-file-card').get_by_text('备用精选新名称', exact=False).wait_for()
        await page.screenshot(path=str(OUT / 'corpus-txt-library.png'))
        await page.locator('.messager-corpus-file-card').get_by_role('button', name='切回手动编辑', exact=True).click()
        await page.locator('#messager-messages').wait_for(state='visible')
        for width in (390, 320):
            await page.set_viewport_size({'width': width, 'height': 950})
            await page.wait_for_timeout(80)
            bounds = await page.evaluate('''()=>({width:innerWidth,scroll:document.documentElement.scrollWidth,buttons:[...document.querySelectorAll('main button,.sidebar button')].filter(el=>el.getBoundingClientRect().width && el.getBoundingClientRect().right>innerWidth+1).length})''')
            assert bounds['scroll'] <= width + 1 and bounds['buttons'] == 0, bounds
        await page.set_viewport_size({'width': 1440, 'height': 1020})

        # Verify pure public mode (without local-corpus.json): generator/refresh dropdowns hidden, manual tools stay visible
        messager_data['local_corpus'] = {'available': False, 'count': 0, 'categories': {}}
        await page.get_by_role('button', name='签到工作台', exact=True).click()
        await page.get_by_role('button', name='群聊发言', exact=True).click()
        await page.get_by_text('公开源码不含预置语料', exact=False).wait_for()
        assert await page.locator('#messager-corpus-category').count() == 0
        assert await page.locator('[data-action="messager-generate-corpus"]').count() == 0

        # Verify topbar "手机遥控" modal opens, renders SVG QR code + loopback enable form, submits POST /api/remote-access, and updates on URL change
        await page.locator('#remote-mobile-btn').click()
        await page.locator('#remote-qr-frame svg path').wait_for()
        await page.locator('#modal').get_by_text('仅监听本机提示', exact=False).wait_for()
        await page.locator('#remote-access-enable-form').wait_for(state='visible')
        await page.locator('#remote-access-enable-form button[type="submit"]').click()
        await page.wait_for_function("() => localStorage.getItem('gui_token') === 'demo-auto-tok'")
        assert any(p['path'] == '/api/remote-access' and p['body'].get('enable_remote') is True for p in posts), posts
        await page.locator('#modal [data-action="detect-remote-public-ip"]').click()
        await page.wait_for_function("() => document.querySelector('#remote-url-input')?.value === 'http://203.0.113.10:8577/m'")
        await page.locator('#remote-final-url').get_by_text('http://203.0.113.10:8577/m', exact=False).wait_for()
        await page.locator('#modal [data-action="save-remote-public-url"]').click()
        await page.locator('#notifications .toast').get_by_text('已保存为默认手机访问地址', exact=False).wait_for()
        assert any(
            p['path'] == '/api/remote-access'
            and p['body'].get('public_url') == 'http://203.0.113.10:8577/m'
            and p['body'].get('restart') is False
            and p['body'].get('generate_token') is False
            for p in posts
        ), posts
        remote_state['deferred_restart'] = True
        await page.locator('#remote-access-enable-form button[type="submit"]').click()
        await page.locator('#notifications .toast').get_by_text('未自动重启', exact=False).wait_for()
        assert await page.locator('#remote-access-err').is_hidden()
        remote_state['deferred_restart'] = False
        await page.evaluate("() => { localStorage.removeItem('gui_token'); sessionStorage.removeItem('gui_token'); }")
        await page.locator('#remote-url-input').fill('https://example.invalid/m')
        await page.locator('#remote-final-url').get_by_text('https://example.invalid/m', exact=False).wait_for()
        await page.locator('#modal').get_by_role('button', name='关闭', exact=True).click()
        assert await page.locator('[data-action="messager-refresh-corpus"]').count() == 0
        assert await page.get_by_role('button', name='长文拆句', exact=True).is_visible()
        assert await page.get_by_role('button', name='导入 .txt', exact=True).is_visible()

        corpus_check = await page.evaluate("""async () => {
            const m = await import('/static/corpus.js');
            const single = m.generateMessagerCorpus('', 40, {
                categorizedBlocks: {
                    cold_joke: [['单句一'], ['单句二']],
                    skit: [['段子前一句', '段子后一句']],
                },
                category: 'cold_joke',
            });
            const multi = m.generateMessagerCorpus('', 40, {
                categorizedBlocks: {
                    cold_joke: [['单句一'], ['单句二']],
                    skit: [['段子前一句', '段子后一句']],
                },
                category: 'skit',
            });
            return {singleMulti: single.multiLineBlocks, multiMulti: multi.multiLineBlocks};
        }""")
        assert corpus_check == {'singleMulti': False, 'multiMulti': True}, corpus_check

        # Verify max_per_minute rate limit toggle, preset button, save payload, start modal and picker popover bounds
        messager_data['local_corpus'] = {'available': False, 'count': 0, 'categories': {}}
        await page.locator('#messager-rate-limit-enabled').check()
        await page.locator('[data-action="messager-mpm-preset"][data-mpm="5"]').click()
        assert await page.locator('#messager-max-per-minute').input_value() == '5'
        await page.locator('#messager-max-per-minute').fill('3')
        async with page.expect_response('**/api/messager/tasks'):
            await page.get_by_role('button', name='保存为常用预设', exact=True).click()
        saved_tasks_post = next(reversed([p['body'] for p in posts if p['path'] == '/api/messager/tasks']))
        assert any(t.get('max_per_minute') == 3 for t in saved_tasks_post.get('tasks', [])), saved_tasks_post
        await page.locator('.messager-preset-card').get_by_text('≤3 条/分', exact=False).wait_for()
        await main_action(page, '立即启动发送')
        await page.locator('#modal').get_by_text('每分钟限速 ≤3 条/60秒', exact=False).wait_for()
        await page.locator('#modal').get_by_role('button', name='返回检查', exact=True).click()
        await page.locator('#messager-stop-enabled').check()
        await page.locator('[data-action="toggle-messager-picker"][data-picker-target="messager-stop"]').click()
        pop_bounds = await page.evaluate('''() => {
            const p = document.querySelector('.picker-popover');
            const tb = document.querySelector('.topbar');
            if (!p) return null;
            const r = p.getBoundingClientRect();
            const tr = tb ? tb.getBoundingClientRect() : {bottom: 0};
            return {top: r.top, right: r.right, innerWidth, topbarBottom: tr.bottom, width: r.width};
        }''')
        assert pop_bounds and pop_bounds['width'] >= 260 and pop_bounds['top'] >= 0 and pop_bounds['right'] <= pop_bounds['innerWidth'] + 1 and pop_bounds['top'] >= pop_bounds['topbarBottom'] - 1, pop_bounds
        await page.keyboard.press('Escape')

        # Verify messager authorization bar + modal (detect UID, import token, sync revocation, remove token)
        await page.locator('#messager-auth-bar').wait_for(state='visible')
        await page.locator('#messager-auth-bar').get_by_text('UID 711111111', exact=False).wait_for()
        await page.locator('#messager-auth-bar [data-action="messager-open-auth-modal"]').click()
        await page.locator('#messager-auth-import-form').wait_for(state='visible')
        modal_auth_txt = await page.locator('#modal').inner_text()
        assert '未启用' not in modal_auth_txt and '已授权 · 永久有效' in modal_auth_txt, modal_auth_txt
        await page.locator('#messager-auth-import-form [data-action="messager-detect-uid"]').click()
        await page.locator('#messager-auth-import-form').get_by_text('UID 722222222', exact=False).wait_for()
        await page.locator('#messager-auth-tokens-input').fill('TCML1.demo2.sig')
        await page.locator('#messager-auth-import-form').get_by_role('button', name='验证并激活授权码', exact=True).click()
        await page.locator('#messager-auth-import-form').get_by_text('demo_2', exact=False).wait_for()
        await page.locator('#messager-auth-import-form [data-action="messager-sync-auth"]').click()
        await page.locator('#messager-auth-import-form .messager-auth-rev-foot').get_by_text('seq 2', exact=False).wait_for()
        await page.locator('#messager-auth-import-form [data-action="messager-remove-auth"][data-jti="demo_2"]').click()
        await page.locator('#messager-auth-import-form [data-action="close-modal"]').first.click()

        # Verify desktop v1.11.0 fixes: stop_time focusout normalization, syncMessagerRuntime preserves preset auth badge, and modal updates presets live
        await page.locator('#messager-stop-enabled').check()
        await page.locator('#messager-stop-time').fill('9:05')
        await page.locator('#messager-stop-time').dispatch_event('focusout')
        assert await page.locator('#messager-stop-time').input_value() == '09:05'

        # Add preset bound to 示例账号乙 while unauthorized -> auth badge appears on #messager-presets
        await page.locator('#messager-presets').locator('.messager-preset-card').first.wait_for()
        messager_data['tasks'].append({
            'id': 'preset-auth-b', 'name': '乙未授权测试方案', 'account': '示例账号乙',
            'chat': '-201', 'title': '匿名论坛群', 'messages': ['你好'], 'order': 'random',
            'total_count': 10, 'batch_size': 5, 'interval_min_seconds': 5, 'interval_max_seconds': 15,
            'rest_min_seconds': 120, 'rest_max_seconds': 240,
        })
        messager_data['auth']['accounts']['示例账号乙'].update(authorized=False, status='unauthorized')
        # Trigger runtime sync via /api/messager + status change while keeping form focus
        status['messager']['runs'] = [{'run_id': 'sync-badge-check', 'account': '示例账号甲', 'chat': '-101', 'target_name': '日常交流群', 'status': 'paused', 'sent_count': 1, 'total_count': 5, 'max_per_minute': 3, 'can_adjust': True, 'adjustable_remaining': 4, 'task': messager_data['tasks'][0], 'logs': []}]
        status['messager']['active'] = True
        messager_data['runs'] = copy.deepcopy(status['messager']['runs'])
        await page.locator('#messager-stop-time').focus()
        await page.locator('[data-preset-id="preset-auth-b"] .tag-auth-failed').wait_for(state='visible', timeout=6000)
        # Clear runtime slot and verify importing demo_2 removes preset badge even while modal stays open
        messager_data['runs'] = []
        status['messager'].update(runs=[], active=False)
        await page.locator('#messager-auth-bar [data-action="messager-open-auth-modal"]').click()
        await page.locator('#messager-auth-tokens-input').fill('TCML1.demo2.sig')
        await page.locator('#messager-auth-import-form').get_by_role('button', name='验证并激活授权码', exact=True).click()
        await page.locator('[data-preset-id="preset-auth-b"] .tag-auth-failed').wait_for(state='detached')
        await page.locator('#messager-auth-import-form [data-action="messager-remove-auth"][data-jti="demo_2"]').click()
        await page.locator('[data-preset-id="preset-auth-b"] .tag-auth-failed').wait_for(state='visible')
        # Verify #messager-account <option> text syncs live via renderMessagerAuthBarOnly()
        opt_before = await page.locator('#messager-account option[value="示例账号甲"]').text_content()
        assert '已授权' in (opt_before or ''), opt_before
        messager_data['auth']['accounts']['示例账号甲'].update(authorized=False, status='unauthorized')
        await page.locator('#messager-auth-import-form [data-action="messager-sync-auth"]').click()
        await page.wait_for_function("() => (document.querySelector('#messager-account option[value=\"示例账号甲\"]')?.textContent || '').includes('未授权')")
        messager_data['auth']['accounts']['示例账号甲'].update(authorized=True, status='active')
        await page.locator('#messager-auth-import-form [data-action="messager-sync-auth"]').click()
        await page.wait_for_function("() => (document.querySelector('#messager-account option[value=\"示例账号甲\"]')?.textContent || '').includes('已授权')")

        # v1.11.2 auth modal regression: unlogged account distinction, CSS neutral tag & spacing/overflow, and draft/focus retention
        cfg['accounts'].append({'name': '示例账号丙', 'groups': []})
        messager_data['auth']['authorized_count'] = 1
        messager_data['auth']['account_count'] = 3
        messager_data['auth']['logged_in_account_count'] = 2
        messager_data['auth']['accounts']['示例账号丙'] = {
            'account': '示例账号丙', 'uid': '', 'uid_known': False, 'logged_in': False,
            'uid_source': '', 'authorized': False, 'status': 'not_logged_in',
            'jti': '', 'expires_at': 0, 'expires_label': '尚未登录', 'permanent': False,
            'note': '', 'reason': '账号「示例账号丙」尚未扫码登录 Telegram，请先在「账号与规则」完成登录后再识别 UID 与授权',
        }
        await page.locator('#messager-auth-import-form [data-action="messager-sync-auth"]').click()
        await page.locator('#messager-auth-bar').get_by_text('已授权 1 / 2 个已登录账号（1 个未登录）', exact=False).wait_for()
        await page.locator('#modal .tag-auth-pending').filter(has_text='尚未登录').wait_for(state='visible')
        await page.locator('#modal').get_by_text('尚未登录 Telegram（无需识别 UID）', exact=True).wait_for()
        modal_v1112_txt = await page.locator('#modal').inner_text()
        assert '未启用' not in modal_v1112_txt, modal_v1112_txt
        assert await page.locator('#modal [data-action="messager-detect-uid"][data-account="示例账号丙"]').count() == 0
        auth_layout = await page.evaluate('''() => {
            const modal = document.querySelector('#modal');
            const pendingTag = modal?.querySelector('.tag-auth-pending');
            const tagBg = pendingTag ? getComputedStyle(pendingTag).backgroundColor : '';
            const lists = [...(modal?.querySelectorAll('.messager-auth-list') || [])];
            const listClip = lists.some(el => el.scrollHeight > el.clientHeight + 2);
            const titleRow = document.querySelector('#messager-auth-bar .messager-auth-title-row')?.getBoundingClientRect();
            const accRow = document.querySelector('#messager-auth-bar .messager-auth-account-row')?.getBoundingClientRect();
            const gap = (titleRow && accRow) ? (accRow.top - titleRow.bottom) : -1;
            return { tagBg, listClip, gap };
        }''')
        assert auth_layout['tagBg'] and not auth_layout['tagBg'].startswith(('rgba(0, 122, 255', 'rgb(0, 122, 255')), auth_layout
        assert not auth_layout['listClip'], auth_layout
        assert auth_layout['gap'] >= 6, auth_layout
        await page.locator('#messager-auth-tokens-input').focus()
        await page.locator('#messager-auth-tokens-input').fill('DRAFT-KEEP-123')
        await page.evaluate("() => { window.__authInp = document.querySelector('#messager-auth-tokens-input'); }")
        await page.wait_for_timeout(1300)
        assert await page.evaluate("() => document.querySelector('#messager-auth-tokens-input') === window.__authInp && document.querySelector('#messager-auth-tokens-input').value === 'DRAFT-KEEP-123' && document.activeElement?.id === 'messager-auth-tokens-input'")
        await page.locator('#messager-auth-tokens-input').fill('')
        await page.locator('#messager-auth-import-form [data-action="close-modal"]').first.click()

        async def load_first_preset(*, expect_confirm=False):
            await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="load-messager-preset"]').click()
            confirm_btn = page.locator('#modal [data-action="confirm-messager-switch"]')
            if expect_confirm:
                await confirm_btn.wait_for(state='visible')
                await confirm_btn.click()
                await page.locator('#modal').wait_for(state='hidden')
            elif await confirm_btn.is_visible():
                await confirm_btn.click()
                await page.locator('#modal').wait_for(state='hidden')

        # v1.12.1 + v1.20.0: 脏草稿切换预设弹出确认框保护；确认载入后修改草稿且取消同步保存提交编辑后草稿
        await load_first_preset()
        cur_tot = int(await page.locator('#messager-total').input_value() or '10')
        dirty_tot = cur_tot + 3
        await page.locator('#messager-total').fill(str(dirty_tot))
        # 验证脏草稿点「载入配置」被保护弹窗拦截，点「返回继续编辑」草稿保留
        await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="load-messager-preset"]').click()
        await page.locator('#modal [data-action="confirm-messager-switch"]').wait_for(state='visible')
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')
        assert int(await page.locator('#messager-total').input_value()) == dirty_tot
        await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="run-messager-preset"]').click()
        await page.locator('#messager-save-before-start').wait_for(state='visible')
        await page.locator('#messager-save-before-start').uncheck()
        await page.locator('#modal [data-action="confirm-start-messager"]').click()
        await page.locator('#modal').wait_for(state='hidden')
        last_dirty_start = [p['body'] for p in posts if p['path'] == '/api/messager/start'][-1]
        assert last_dirty_start.get('total_count') == dirty_tot and 'preset_id' not in last_dirty_start, last_dirty_start
        await page.locator('[data-action="stop-messager"]').first.click()
        await page.locator('#messager-total:not([disabled])').wait_for()

        # v1.14.0: 已保存预设通过顶栏「立即启动发送」且保持勾选保存时仍携带 preset_id；新建空白草稿不显示「启动前同步保存」
        await load_first_preset(expect_confirm=True)
        cur_tot_114 = int(await page.locator('#messager-total').input_value() or '10')
        await page.locator('#messager-total').fill(str(cur_tot_114 + 2))
        await page.locator('main .page-heading [data-action="start-messager"]').click()
        await page.locator('#messager-save-before-start').wait_for(state='visible')
        assert await page.locator('#messager-save-before-start').is_checked()
        async with page.expect_response('**/api/messager/start'):
            await page.locator('#modal [data-action="confirm-start-messager"]').click()
        await page.locator('#modal').wait_for(state='hidden')
        last_saved_start = [p['body'] for p in posts if p['path'] == '/api/messager/start'][-1]
        assert last_saved_start.get('preset_id'), last_saved_start
        await page.locator('[data-action="stop-messager"]').first.click()
        await page.locator('#messager-total:not([disabled])').wait_for()

        # 新建空白草稿不出现「启动前同步保存」勾选框；且 batch_size === 1 时不误显示「批间休息」
        await page.locator('main .page-heading [data-action="new-messager-draft"]').click()
        if await page.locator('#modal [data-action="confirm-messager-switch"]').is_visible():
            await page.locator('#modal [data-action="confirm-messager-switch"]').click()
            await page.locator('#modal').wait_for(state='hidden')
        await page.locator('#messager-chat').fill('-101')
        await page.locator('#messager-total').fill('5')
        await page.locator('#messager-batch').fill('1')
        await page.locator('#messager-messages').fill('匿名回归测试消息内容一\n匿名回归测试消息内容二')
        await page.locator('main .page-heading [data-action="start-messager"]').click()
        await page.locator('#modal [data-action="confirm-start-messager"]').wait_for(state='visible')
        assert await page.locator('#messager-save-before-start').count() == 0
        start_modal_txt = await page.locator('#modal').inner_text()
        assert '批间休息' not in start_modal_txt, start_modal_txt
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')

        # v1.14.1 & v1.14.2: 预约弹窗取消勾选同步保存预览回退 + 停止时间早于预约窗结束时间前端预检
        await load_first_preset(expect_confirm=True)
        saved_tot_v1141 = int(await page.locator('#messager-total').input_value() or '10')
        dirty_tot_v1141 = saved_tot_v1141 + 11
        await page.locator('#messager-total').fill(str(dirty_tot_v1141))
        await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="messager-preset-reserve"]').click()
        await page.locator('#reserve-save-before-submit').wait_for(state='visible')
        assert f'共 {dirty_tot_v1141} 条' in (await page.locator('#reserve-preset-meta').inner_text())
        await page.locator('#reserve-save-before-submit').uncheck()
        assert f'共 {saved_tot_v1141} 条' in (await page.locator('#reserve-preset-meta').inner_text())
        # 勾选保存并测试当草稿启用 stop_time 早于预约窗结束时间时，前端直接报错拦截不提交 /api/messager/reserve
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')
        await page.locator('#messager-stop-enabled').check()
        await page.locator('#messager-stop-time').fill('20:15')
        await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="messager-preset-reserve"]').click()
        await page.locator('#reserve-start-time').fill('20:00')
        await page.locator('#reserve-end-time').fill('20:30')
        reserve_posts_before = len([p for p in posts if p['path'] == '/api/messager/reserve'])
        await page.locator('#messager-reserve-form button[type="submit"]').click()
        await page.locator('#reserve-error').wait_for(state='visible')
        assert '早于预约启动窗口结束时间' in (await page.locator('#reserve-error').inner_text())
        assert len([p for p in posts if p['path'] == '/api/messager/reserve']) == reserve_posts_before
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')
        await page.locator('#messager-stop-enabled').uncheck()

        # v1.14.1: 手机遥控弹窗已有自定义 public_url 时，清空并保存不会把旧自定义公网地址弹回输入框
        remote_state['public_url'] = 'https://custom.example.invalid/m'
        await page.locator('#remote-mobile-btn').click()
        assert await page.locator('#remote-url-input').input_value() == 'https://custom.example.invalid/m'
        await page.locator('#remote-url-input').fill('')
        await page.locator('#modal [data-action="save-remote-public-url"]').click()
        await page.wait_for_function("() => { const v = (document.querySelector('#remote-url-input')?.value || '').trim(); return Boolean(v) && v !== 'https://custom.example.invalid/m'; }")
        assert await page.locator('#remote-qr-frame svg path').count() > 0
        await page.locator('#modal [data-action="close-modal"]').first.click()

        # v1.14.3: 1 秒倒计时定时器原地刷新 .messager-phase-line 不重建 #messager-runtime-card 子节点 + 暂停调参关闭撤回不发 delete_after_seconds
        paused_slot = {
            'run_id': 'run-v1143-p', 'account': '示例账号甲', 'chat': '-1001',
            'target_name': '示例交流群', 'status': 'paused', 'paused': True,
            'phase': '已暂停（待恢复）', 'sent_count': 2, 'total_count': 10,
            'adjustable_remaining': 8, 'batch_size': 5,
            'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'rest_min_seconds': 60, 'rest_max_seconds': 120,
            'delete_after_enabled': True, 'delete_after_seconds': 60,
            'next_send_at': '2099-01-01T00:00:00Z',
            'task': copy.deepcopy(messager_data['tasks'][0]),
            'logs': [],
        }
        messager_data['runs'] = [copy.deepcopy(paused_slot)]
        status['messager']['runs'] = [copy.deepcopy(paused_slot)]
        status['messager']['active'] = True
        status['messager']['status'] = 'paused'
        async with page.expect_response('**/api/status'):
            pass
        await page.locator('#messager-runtime-card .messager-adjust-box').wait_for(state='visible')
        await page.evaluate("() => { window.__rtHeadRef = document.querySelector('#messager-runtime-card .messager-runtime-head'); }")
        await page.wait_for_timeout(1200)
        assert await page.evaluate("() => window.__rtHeadRef === document.querySelector('#messager-runtime-card .messager-runtime-head')"), '1s countdown should patch in-place without rebuilding runtime card'
        # 关闭自动撤回并将秒数置空，提交应用调整不应下发非法 delete_after_seconds
        await page.locator('.messager-adjust-box [data-adjust-field="delete_after_seconds"]').fill('')
        await page.locator('.messager-adjust-box [data-adjust-field="delete_after_enabled"]').uncheck()
        adj_before = len([p for p in posts if p['path'] == '/api/messager/adjust'])
        await page.locator('.messager-adjust-box [data-action="apply-messager-adjust"]').click()
        await page.wait_for_function(f"() => true")
        await page.wait_for_timeout(200)
        adj_posts = [p for p in posts if p['path'] == '/api/messager/adjust']
        assert len(adj_posts) > adj_before
        assert 'delete_after_seconds' not in adj_posts[-1]['body'], adj_posts[-1]['body']
        messager_data['runs'] = []
        status['messager']['runs'] = []
        status['messager']['active'] = False
        status['messager']['status'] = 'idle'

        # v1.14.5: 全过期子时段启动弹窗切换 #messager-ignore-windows 实时禁用/启用确认按钮与告警，且计划摘要同步变化
        past_preset = {
            'id': 'preset-all-ended-1145', 'name': '全过期时段测试', 'account': '示例账号甲',
            'chat': '-101', 'title': '日常交流群', 'messages': ['匿名测试语句甲', '匿名测试语句乙'],
            'order': 'random', 'total_count': 6, 'batch_size': 3,
            'interval_min_seconds': 5, 'interval_max_seconds': 10,
            'rest_min_seconds': 60, 'rest_max_seconds': 120,
            'windows_enabled': True,
            'windows': [{'id': 'w-past-1', 'start_time': '00:05', 'end_time': '00:15', 'count': 6}],
        }
        messager_data['tasks'].append(past_preset)
        status['server_time'] = 1797336000  # 2026-12-15 20:00 HKT
        await page.get_by_role('button', name='签到工作台', exact=True).click()
        await page.get_by_role('button', name='群聊发言', exact=True).click()
        await page.locator('[data-preset-id="preset-all-ended-1145"] [data-action="run-messager-preset"]').click()
        await page.locator('#messager-ignore-windows').wait_for(state='visible')
        assert await page.locator('#messager-ignore-windows').is_checked()
        assert not await page.locator('#modal [data-action="confirm-start-messager"]').is_disabled()
        assert '本次忽略时间段限制' in (await page.locator('#modal').inner_text())
        await page.locator('#messager-ignore-windows').uncheck()
        assert await page.locator('#modal [data-action="confirm-start-messager"]').is_disabled()
        await page.locator('#messager-start-modal-err').wait_for(state='visible')
        await page.locator('#messager-ignore-windows').check()
        assert not await page.locator('#modal [data-action="confirm-start-messager"]').is_disabled()
        await page.locator('#messager-start-modal-err').wait_for(state='hidden')
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')
        messager_data['tasks'] = [t for t in messager_data['tasks'] if t.get('id') != 'preset-all-ended-1145']

        # v1.16.0: 1) 预约弹窗前端拦截每日定时签到 ±30 分钟冲突且绝不提前保存草稿；2) 启动弹窗切换 #messager-save-before-start 保留焦点
        await load_first_preset()
        orig_tot_116 = int(await page.locator('#messager-total').input_value() or '10')
        await page.locator('#messager-total').fill(str(orig_tot_116 + 7))
        await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="messager-preset-reserve"]').click()
        await page.locator('#reserve-start-time').fill('08:45')
        await page.locator('#reserve-end-time').fill('09:15')
        tasks_posts_before = len([p for p in posts if p['path'] == '/api/messager/tasks'])
        res_posts_before = len([p for p in posts if p['path'] == '/api/messager/reserve'])
        await page.locator('#messager-reserve-form button[type="submit"]').click()
        await page.locator('#reserve-error').filter(has_text='至少间隔 30 分钟').wait_for(state='visible')
        assert len([p for p in posts if p['path'] == '/api/messager/tasks']) == tasks_posts_before
        assert len([p for p in posts if p['path'] == '/api/messager/reserve']) == res_posts_before
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')

        await page.locator('#messager-presets .messager-preset-card').first.locator('[data-action="run-messager-preset"]').click()
        await page.locator('#messager-save-before-start').wait_for(state='visible')
        await page.locator('#messager-save-before-start').focus()
        await page.locator('#messager-save-before-start').uncheck()
        assert await page.evaluate("document.activeElement?.id === 'messager-save-before-start'")
        await page.locator('#modal [data-action="close-modal"]').first.click()
        await page.locator('#modal').wait_for(state='hidden')

        # v1.20.0: 账号切换解绑原账号预设 ID 与目标群聊，避免篡改运行中预设
        if not any(a.get('name') == '示例账号乙' for a in status.get('accounts', [])):
            status['accounts'].append({'name': '示例账号乙', 'status': '上次已登录', 'total': 0, 'done': 0, 'groups': []})
        if not any(a.get('name') == '示例账号乙' for a in cfg.get('accounts', [])):
            cfg['accounts'].append({'name': '示例账号乙', 'groups': []})
        await page.reload()
        await page.locator('#messager-account').wait_for(state='visible')
        await page.wait_for_function("() => Boolean(document.querySelector('#messager-account option[value=\"示例账号乙\"]'))", timeout=8000)
        await load_first_preset()
        assert await page.locator('#messager-chat').input_value()
        await page.locator('#messager-account').select_option('示例账号乙')
        assert await page.locator('#messager-chat').input_value() == ''
        assert await page.locator('#messager-presets .messager-preset-card.is-selected').count() == 0

        await browser.close()

    assert not errors, errors
    result = {
        'passed': True,
        'js_errors': errors,
        'writes_intercepted': len(posts),
        'checks': [
            'daily_limit_removed', 'forum_chooser', 'target_probe', 'corpus_generate_6plus_han', 'corpus_dedup',
            'risk_block_below_3s', 'total_batch_rest_always_visible', 'optional_multi_windows_add_sync',
            'window_checkin_30m_conflict', 'daily_window_toggle', 'preset_save_duplicate',
            'decoupled_weekly_reservation', 'window_min_count', 'estimated_completion_time',
            'start_pause_resume_stop', 'halted_risk_banner', 'multi_account_parallel_cards', 'responsive_320px', 'dark_theme',
        ],
    }
    (OUT / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(result))


async def main_action(page, label):
    await page.locator('main .page-heading').get_by_role('button', name=label, exact=True).click()


if __name__ == '__main__':
    asyncio.run(main())
