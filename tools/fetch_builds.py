"""Fetch all configured successful native CI packages for this exact source commit."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
import urllib.parse
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.publish_release import credential
from tools.build_portable import TARGETS, artifact_paths, validate_artifact


class ArtifactRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected=super().redirect_request(req,fp,code,msg,headers,newurl)
        if redirected is None:
            return None
        if urllib.parse.urlsplit(req.full_url).hostname != urllib.parse.urlsplit(newurl).hostname:
            redirected.remove_header('Authorization')
        return redirected


def _download_target(target, item, headers, version, head):
    opener=urllib.request.build_opener(ArtifactRedirect)
    dist_dir=ROOT/'dist'
    dist_dir.mkdir(exist_ok=True)
    fd,tmp_raw=tempfile.mkstemp(prefix=f'.fetch-{target}-',suffix='.zip',dir=dist_dir)
    os.close(fd)
    tmp_zip=Path(tmp_raw)
    paths=artifact_paths(dist_dir,version,target)
    try:
        with opener.open(urllib.request.Request(item['archive_download_url'],headers=headers),timeout=120) as r:
            total=int(r.headers.get('Content-Length') or 0)
            got=reported=0
            with tmp_zip.open('wb') as out:
                while chunk:=r.read(256*1024):
                    out.write(chunk)
                    got+=len(chunk)
                    if got-reported>=16*1024*1024:
                        print(f'Downloading {target}: {got}/{total or "?"}',flush=True)
                        reported=got
        with ZipFile(tmp_zip) as z:
            if set(z.namelist())!={p.name for p in paths}:raise ValueError('Unexpected build artifact files')
            staged=[]
            for path in paths:
                part=path.with_name('.part-'+path.name)
                with z.open(path.name) as src, part.open('wb') as dst:
                    while blk:=src.read(256*1024):
                        dst.write(blk)
                staged.append((part, path))
        pkg_part, sha_part = staged[0][0], staged[1][0]
        if sha_part.read_text(encoding='ascii').split()[0]!=hashlib.sha256(pkg_part.read_bytes()).hexdigest():
            raise ValueError('Build checksum mismatch')
        validate_artifact(pkg_part,version,target,head)
        for part, path in staged:
            os.replace(part, path)
    finally:
        tmp_zip.unlink(missing_ok=True)
        for path in paths:
            path.with_name('.part-'+path.name).unlink(missing_ok=True)
    print(f'Verified {paths[0].name}',flush=True)
    return target, paths[0].name


_DEFAULT_REPO_URL='https://github.com/ElmaTony/telegram-checkin'


def _repository():
    remote=subprocess.check_output(['git','remote','get-url','origin'],cwd=ROOT,text=True).strip()
    for pat in (
        r'https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?',
        r'git@github\.com:([\w.-]+/[\w.-]+?)(?:\.git)?',
        r'ssh://git@github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?',
    ):
        match=re.fullmatch(pat,remote)
        if match:
            return match[1]
    raise RuntimeError(f'无法解析 GitHub 仓库地址：{remote}')


def main():
    head=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    version=(ROOT/'VERSION').read_text(encoding='utf-8').strip()
    base=f'https://api.github.com/repos/{_repository()}'
    headers={'Authorization':'Bearer '+credential(),'Accept':'application/vnd.github+json','User-Agent':'telegram-checkin-build-fetch','X-GitHub-Api-Version':'2022-11-28'}
    opener=urllib.request.build_opener(ArtifactRedirect)
    def get(url):
        with opener.open(urllib.request.Request(url,headers=headers),timeout=90) as r:
            return json.load(r)
    runs=get(base+'/actions/workflows/build.yml/runs?per_page=30&head_sha='+head)['workflow_runs']
    matching=[r for r in runs if r['head_sha']==head]
    success_runs=[r for r in matching if r['conclusion']=='success']
    if not success_runs:
        pending=[r for r in matching if r.get('status')!='completed']
        failed=[r for r in matching if r.get('status')=='completed' and r.get('conclusion')!='success']
        if pending:
            raise RuntimeError(f'当前提交的独立包 CI 构建仍在执行（status={pending[0].get("status")}）：{pending[0].get("html_url","")}')
        if failed:
            raise RuntimeError(f'当前提交的独立包 CI 构建未成功（conclusion={failed[0].get("conclusion")}）：{failed[0].get("html_url","")}')
        raise RuntimeError('未找到当前提交的独立包 CI 构建记录；请确认已推送并触发 GitHub Actions')
    run=None
    items={}
    missing_targets=[]
    for cand in success_runs:
        artifacts=get(cand['artifacts_url']+'?per_page=100')['artifacts']
        cand_items={}
        cand_missing=[]
        for target in TARGETS:
            item=next((a for a in artifacts if a['name']=='portable-'+target and not a['expired']),None)
            if item:
                cand_items[target]=item
            else:
                cand_missing.append(target)
        if not cand_missing:
            run=cand
            items=cand_items
            break
        if not missing_targets:
            missing_targets=cand_missing
    if not run:
        raise RuntimeError('缺少平台构建：'+', '.join(missing_targets))
    (ROOT/'dist').mkdir(exist_ok=True)
    downloaded={}
    with ThreadPoolExecutor(max_workers=len(TARGETS)) as pool:
        futures={pool.submit(_download_target,t,items[t],headers,version,head):t for t in TARGETS}
        for fut in as_completed(futures):
            t, name=fut.result()
            downloaded[t]=name
    result=[downloaded[t] for t in TARGETS]
    print(json.dumps({'workflow':run['html_url'],'commit':head,'downloaded':result}))


if __name__=='__main__':main()
