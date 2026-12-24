"""Reject runtime data, actual local identifiers, keys and unreviewed public images."""
import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit
import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.package_release import source_files, SECRETS


def _iter_local_corpus_values(path):
    if not path.is_file():
        return
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    if not isinstance(payload, dict):
        return
    cats = payload.get('categories')
    if isinstance(cats, dict):
        for blocks in cats.values():
            if not isinstance(blocks, list):
                continue
            for item in blocks:
                if isinstance(item, list):
                    for line in item:
                        if isinstance(line, str) and line.strip():
                            yield line.strip()
                elif isinstance(item, str) and item.strip():
                    yield item.strip()
    for line in (payload.get('historical_lines') or []):
        if isinstance(line, str) and line.strip():
            yield line.strip()


def private_values(root=ROOT):
    values=set()
    if (root/'config.yaml').is_file():
        cfg=yaml.safe_load((root/'config.yaml').read_text(encoding='utf-8')) or {}
        def _add_proxy(proxy_raw):
            if isinstance(proxy_raw, str) and proxy_raw.strip():
                proxy_str=proxy_raw.strip()
                parsed=urlsplit(proxy_str if '://' in proxy_str else f'http://{proxy_str}')
                host=(parsed.hostname or '').strip().lower()
                if (host and host not in ('127.0.0.1','localhost','::1')) or parsed.username or parsed.password:
                    values.add(proxy_str)
                    if host and host not in ('127.0.0.1','localhost','::1') and len(host)>=6:
                        values.add(host)
                    if parsed.password and len(parsed.password)>=6:
                        values.add(parsed.password)
        _add_proxy(cfg.get('web_proxy'))
        gui_tok=cfg.get('gui_token')
        if isinstance(gui_tok, str) and gui_tok.strip():
            values.add(gui_tok.strip())
        gui_pub=cfg.get('gui_public_url')
        if isinstance(gui_pub, str) and gui_pub.strip():
            pub_str=gui_pub.strip()
            values.add(pub_str)
            pub_host=(urlsplit(pub_str).hostname or '').strip()
            if pub_host and pub_host.lower() not in ('127.0.0.1','localhost','::1'):
                values.add(pub_host)
        au_cfg=cfg.get('auto_update')
        if isinstance(au_cfg, dict):
            _add_proxy(au_cfg.get('proxy'))
        for account in cfg.get('accounts',[]):
            if not isinstance(account, dict):
                continue
            acc_name=str(account.get('name') or '').strip()
            if acc_name:
                values.add(acc_name)
            _add_proxy(account.get('web_proxy'))
            for group in account.get('groups',[]):
                if isinstance(group, dict):
                    for key in ('chat','title','topic','folder','share_group'):
                        val=str(group.get(key) or '').strip()
                        if val:
                            values.add(val)
    if (root/'data/secrets.json').is_file():
        try:
            secrets=json.loads((root/'data/secrets.json').read_text(encoding='utf-8'))
            if isinstance(secrets, dict):
                values.update(value for value in secrets.values() if isinstance(value,str) and len(value)>12)
        except (OSError, ValueError):
            pass
    values.update(_iter_local_corpus_values(root/'data/local-corpus.json'))
    for rel in ('data/messager.json','data/messager-state.json'):
        path=root/rel
        if not path.is_file():continue
        try:payload=json.loads(path.read_text(encoding='utf-8'))
        except (OSError,ValueError):continue
        tasks=[]
        if isinstance(payload,dict):
            if isinstance(payload.get('tasks'),list):tasks.extend(payload['tasks'])
            if isinstance(payload.get('task'),dict):tasks.append(payload['task'])
            if isinstance(payload.get('runs'),dict):
                for rec in payload['runs'].values():
                    if isinstance(rec,dict) and isinstance(rec.get('task'),dict):
                        tasks.append(rec['task'])
        builtin_titles={'群聊方案','晚间水群方案','当前活动发言','当前活动任务','群聊发言方案'}
        for task in tasks:
            if not isinstance(task,dict):continue
            for key in ('account','chat','title','topic','name'):
                val=str(task.get(key) or '').strip()
                if val and val not in builtin_titles:values.add(val)
            for msg in (task.get('messages') or []):
                if isinstance(msg,str) and msg.strip():values.add(msg.strip())
    corpus_txt_dir = root / 'data' / 'corpus_txt'
    if corpus_txt_dir.is_dir() and not corpus_txt_dir.is_symlink():
        for txt_path in sorted(corpus_txt_dir.glob('*.txt')):
            if not txt_path.is_file() or txt_path.is_symlink():
                continue
            try:
                with txt_path.open('r', encoding='utf-8', errors='replace') as fh:
                    sampled = 0
                    for raw_line in fh:
                        line = raw_line.strip()
                        if len(line) >= 6:
                            values.add(line)
                            sampled += 1
                            if sampled >= 200:
                                break
            except OSError:
                continue
    issuer_key = root / 'data' / 'auth-issuer' / 'issuer.key.json'
    if issuer_key.is_file():
        try:
            kdoc = json.loads(issuer_key.read_text(encoding='utf-8'))
            if isinstance(kdoc, dict):
                seed_b64 = str(kdoc.get('private_seed_b64') or '').strip()
                if len(seed_b64) >= 16:
                    values.add(seed_b64)
        except (OSError, ValueError):
            pass
    # 补充扫描本地账号真实 Telegram 数字 UID 与授权码/台账，避免公开文档或示例混入真实授权凭据
    public_uid_sentinels = {'123456789', '987654321', '12345678', '87654321'}
    def _add_real_uid(raw_uid):
        uid_s = str(raw_uid or '').strip()
        if uid_s.isdigit() and len(uid_s) >= 7 and uid_s not in public_uid_sentinels:
            if not (1000000 <= int(uid_s) <= 1000999):
                values.add(uid_s)
    profiles_dir = root / 'data' / 'web_profiles'
    if profiles_dir.is_dir() and not profiles_dir.is_symlink():
        for uid_file in sorted(profiles_dir.glob('*.uid.json')):
            if not uid_file.is_file() or uid_file.is_symlink():
                continue
            try:
                udoc = json.loads(uid_file.read_text(encoding='utf-8'))
                if isinstance(udoc, dict):
                    _add_real_uid(udoc.get('uid'))
            except (OSError, ValueError):
                continue
    for lic_rel in ('data/messager-license.json', 'data/auth-issuer/issued-ledger.json'):
        lic_path = root / lic_rel
        if not lic_path.is_file() or lic_path.is_symlink():
            continue
        try:
            ldoc = json.loads(lic_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        records = []
        if isinstance(ldoc, dict):
            for key in ('tokens', 'licenses', 'records', 'issued'):
                if isinstance(ldoc.get(key), list):
                    records.extend(ldoc[key])
            if isinstance(ldoc.get('records'), dict):
                records.extend(ldoc['records'].values())
        elif isinstance(ldoc, list):
            records.extend(ldoc)
        for rec in records:
            if isinstance(rec, str) and rec.startswith('TCML1.'):
                values.add(rec.strip())
            elif isinstance(rec, dict):
                jti = str(rec.get('jti') or '').strip()
                if len(jti) >= 6:
                    values.add(jti)
                tok = str(rec.get('token') or '').strip()
                if tok.startswith('TCML1.'):
                    values.add(tok)
                for u in (rec.get('uids') or []):
                    _add_real_uid(u)
    return [value.encode() for value in values if len(value)>=4]


def findings(data, name, values):
    # The public repository URL and its existing author attribution are intentional;
    # they are not Telegram account configuration or a sample account identity.
    scrubbed=re.sub(rb"https://(?:(?:api\.)?github\.com|raw\.githubusercontent\.com)/[^\s)\]'\"<>]+",b'PUBLIC_REPOSITORY_URL',data)
    if name.endswith('LICENSE'):
        scrubbed=re.sub(rb'Copyright[^\n]*',b'PUBLIC_ATTRIBUTION',scrubbed)
    return bool(SECRETS.search(data) or any(value in scrubbed for value in values))


def check(root=ROOT, history=False, additional_private_values=()):
    root=Path(root).resolve()
    values=[*private_values(root),*additional_private_values];files=source_files(root)
    issues=[]
    manifest=json.loads((root/'docs/assets/manifest.json').read_text(encoding='utf-8')) if (root/'docs/assets/manifest.json').exists() else {}
    scanned_names=set()
    for path in files:
        name=path.relative_to(root).as_posix();data=path.read_bytes()
        scanned_names.add(name)
        if path.suffix=='.png':
            if manifest.get(path.name,{}).get('sha256')!=hashlib.sha256(data).hexdigest():issues.append(name+': image is not in the reviewed manifest')
        elif findings(data,name,values):issues.append(name+': private identifier or key detected')
    tracked=subprocess.check_output(['git','ls-files','-z'],cwd=root).decode().split('\0')
    for name in tracked:
        if not name:continue
        if name.startswith(('audit/','data/','history/','logs/','images/')) or name in ('config.yaml','config.yaml.bak','state.json','state.json.bak') or name.endswith('.uid.json'):
            issues.append(name+': runtime file tracked by Git')
            continue
        if name in scanned_names:continue
        p=root/name
        if not p.is_file() or p.is_symlink():continue
        if p.suffix.lower() in ('.png','.jpg','.jpeg','.gif','.ico','.webp'):
            if name.startswith('docs/assets/') and manifest.get(p.name,{}).get('sha256')!=hashlib.sha256(p.read_bytes()).hexdigest():
                issues.append(name+': public image is not in the reviewed manifest')
            continue
        data=p.read_bytes()
        if findings(data,name,values):issues.append(name+': tracked file contains private identifier or key')
    objects=0
    if history:
        rows=subprocess.check_output(['git','rev-list','--objects','HEAD','--branches','--tags'],cwd=root,text=True,encoding='utf-8',errors='replace').splitlines()
        with subprocess.Popen(['git','cat-file','--batch'],cwd=root,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as process:
            for row in rows:
                parts=row.split(' ',1);name=parts[1] if len(parts)>1 else ''
                process.stdin.write((parts[0]+'\n').encode());process.stdin.flush()
                header=process.stdout.readline().decode().split()
                if len(header)<3:continue
                data=process.stdout.read(int(header[2]));process.stdout.read(1);objects+=1
                if header[1] not in ('commit','tag','blob') or header[1]=='blob' and name.endswith(('.png','.jpg')):continue
                if findings(data,name,values):issues.append('history object '+parts[0][:12]+': private identifier or key detected')
            process.stdin.close();process.wait()
    if issues:raise RuntimeError('\n'.join(issues))
    return {'passed':True,'source_files':len(files),'history_objects':objects,'private_values_printed':False,'reviewed_images':len(manifest)}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--history',action='store_true')
    print(json.dumps(check(history=parser.parse_args().history)))
