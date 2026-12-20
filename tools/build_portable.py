"""Build a native standalone directory on the current OS and archive it."""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import re
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ('windows-x64', 'linux-x64', 'linux-arm64', 'macos-x64', 'macos-arm64')
DEPLOY_FILES = ('telegram-checkin.service', 'telegram-checkin-portable.service', 'telegram-checkin.env.example', 'install-cloud.sh')


def copy_deployment_files(folder, root=ROOT):
    destination = folder/'deploy'
    destination.mkdir(exist_ok=True)
    for name in DEPLOY_FILES:
        dst = destination/name
        src_bytes = (root/'deploy'/name).read_bytes()
        if name.endswith(('.sh', '.service', '.env.example')):
            src_bytes = src_bytes.replace(b'\r\n', b'\n')
        dst.write_bytes(src_bytes)
        if name.endswith('.sh') and hasattr(dst, 'chmod'):
            try:
                dst.chmod(dst.stat().st_mode | 0o755)
            except OSError:
                pass


def artifact_paths(root, version, target):
    if not re.fullmatch(r'\d+\.\d+\.\d+',version) or target not in TARGETS:raise ValueError('Invalid artifact identity')
    archive=Path(root)/('telegram-checkin-v'+version+'-'+target+('.zip' if target.startswith('windows') else '.tar.gz'))
    return archive,archive.with_name(archive.name+'.sha256')


def validate_artifact(path, version, target, commit):
    def _sha_stream(file_obj):
        h = hashlib.sha256()
        while chunk := file_obj.read(128 * 1024):
            h.update(chunk)
        return h.hexdigest()

    def _check_safe_member(name):
        if not name or name.startswith(('/', '\\')) or '\\' in name or '..' in Path(name).parts:
            raise ValueError(f'Standalone package contains unsafe path: {name}')

    if path.suffix == '.zip':
        with ZipFile(path) as z:
            seen_names = set()
            for info in z.infolist():
                if info.is_dir():
                    continue
                _check_safe_member(info.filename)
                if info.filename in seen_names:
                    raise ValueError(f'Standalone package contains duplicate entry: {info.filename}')
                seen_names.add(info.filename)
                if ((info.external_attr >> 16) & 0o170000) == 0o120000:
                    raise ValueError(f'Standalone package must not contain symlinks: {info.filename}')
            names = [n for n in seen_names if n.endswith('/NATIVE-MANIFEST.json')]
            if len(names) != 1:
                raise ValueError('Missing standalone manifest')
            manifest_name = names[0]
            prefix = manifest_name[:-len('/NATIVE-MANIFEST.json')]
            manifest = json.loads(z.read(manifest_name))
            sha_map = manifest.get('sha256')
            if not isinstance(sha_map, dict) or not sha_map:
                raise ValueError('Standalone manifest missing sha256 map')
            expected_entries = {f'{prefix}/{rel}' for rel in sha_map}
            expected_entries.add(manifest_name)
            unregistered = sorted(seen_names - expected_entries)
            if unregistered:
                raise ValueError(f'Standalone package contains unregistered files: {unregistered[0]}')
            for rel, expected in sha_map.items():
                _check_safe_member(rel)
                with z.open(f'{prefix}/{rel}', 'r') as fp:
                    if _sha_stream(fp) != str(expected).lower():
                        raise ValueError(f'Standalone package checksum mismatch: {rel}')
    else:
        with tarfile.open(path) as t:
            members = t.getmembers()
            seen_names = set()
            for m in members:
                _check_safe_member(m.name)
                if m.issym() or m.islnk() or not (m.isdir() or m.isfile()):
                    raise ValueError(f'Standalone package must not contain symlinks or special files: {m.name}')
                if m.isfile():
                    if m.name in seen_names:
                        raise ValueError(f'Standalone package contains duplicate entry: {m.name}')
                    seen_names.add(m.name)
            names = [m for m in members if m.isfile() and m.name.endswith('/NATIVE-MANIFEST.json')]
            if len(names) != 1:
                raise ValueError('Missing standalone manifest')
            manifest_member = names[0]
            prefix = manifest_member.name[:-len('/NATIVE-MANIFEST.json')]
            member = t.extractfile(manifest_member)
            if member is None:
                raise ValueError('Missing standalone manifest')
            manifest = json.load(member)
            sha_map = manifest.get('sha256')
            if not isinstance(sha_map, dict) or not sha_map:
                raise ValueError('Standalone manifest missing sha256 map')
            expected_entries = {f'{prefix}/{rel}' for rel in sha_map}
            expected_entries.add(manifest_member.name)
            unregistered = sorted(seen_names - expected_entries)
            if unregistered:
                raise ValueError(f'Standalone package contains unregistered files: {unregistered[0]}')
            by_name = {m.name: m for m in members if m.isfile()}
            for rel, expected in sha_map.items():
                _check_safe_member(rel)
                m_obj = by_name.get(f'{prefix}/{rel}')
                if m_obj is None or not m_obj.isfile():
                    raise ValueError(f'Standalone package missing manifest file: {rel}')
                extracted = t.extractfile(m_obj)
                if extracted is None or _sha_stream(extracted) != str(expected).lower():
                    raise ValueError(f'Standalone package checksum mismatch: {rel}')
    if any(manifest.get(key) != value for key, value in {'version': version, 'target': target, 'commit': commit, 'dirty': False}.items()):
        raise ValueError('Standalone package version, platform or source commit does not match')
    return manifest


def target_name():
    system = {'Windows':'windows', 'Linux':'linux', 'Darwin':'macos'}[platform.system()]
    arch = {'amd64':'x64', 'x86_64':'x64', 'aarch64':'arm64', 'arm64':'arm64'}[platform.machine().lower()]
    target = system+'-'+arch
    if target not in TARGETS:
        raise ValueError('此平台尚未加入发行矩阵')
    return target


def _is_skipped_junk(path):
    return path.name == '.DS_Store' or path.name.startswith('._')


def _iter_archive_files(folder, *, follow_symlinks=False):
    root = Path(folder)
    root_real = os.path.realpath(root)
    results = []

    def _walk(cur_dir, active_reals):
        with os.scandir(cur_dir) as it:
            entries = sorted(it, key=lambda e: e.name)
        for entry in entries:
            if _is_skipped_junk(Path(entry.name)):
                continue
            if entry.is_dir(follow_symlinks=follow_symlinks):
                real = os.path.realpath(entry.path)
                if real in active_reals:
                    raise ValueError(f'Standalone directory contains symlink cycle: {entry.path}')
                _walk(Path(entry.path), active_reals | {real})
            elif entry.is_file(follow_symlinks=follow_symlinks):
                results.append(Path(entry.path))

    _walk(root, {root_real})
    return results


def _sha256_path(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        while chunk := fh.read(128 * 1024):
            h.update(chunk)
    return h.hexdigest()


def build(allow_dirty=False):
    version = (ROOT/'VERSION').read_text(encoding='utf-8').strip()
    dirty = bool(subprocess.check_output(['git','status','--porcelain'], cwd=ROOT))
    if dirty and not allow_dirty:
        raise RuntimeError('发行构建要求工作区干净；本地验证可使用 --allow-dirty，开发包不能发布')
    commit = subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    target = target_name()
    work = ROOT/'build'/'native'
    folder = work/'dist'/'telegram-checkin'
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=False)
        if folder.exists():
            raise RuntimeError(f'Unable to clear previous build folder: {folder}')
    work.mkdir(parents=True, exist_ok=True)
    (ROOT/'build'/'.telegram-checkin-build').write_text('Generated by tools/build_portable.py\n',encoding='utf-8')
    subprocess.run([sys.executable,'-m','PyInstaller','--noconfirm','--clean',
                    '--distpath',str(work/'dist'),'--workpath',str(work/'work'),str(ROOT/'telegram-checkin.spec')],cwd=ROOT,check=True)
    for junk in [p for p in folder.rglob('*') if p.is_file() and _is_skipped_junk(p)]:
        junk.unlink(missing_ok=True)
    for name in ('LICENSE','VERSION'):
        shutil.copy2(ROOT/name, folder/name)
    copy_deployment_files(folder)
    (folder/'START-HERE.txt').write_text(
        'Telegram 签到工作台 '+version+'\n\n'
        '首次运行：telegram-checkin --install-browser（Windows 使用 telegram-checkin.exe）\n'
        'Linux 如缺系统库：sudo ./telegram-checkin --install-browser-deps\n'
        '启动工作台：双击程序，或执行 ./telegram-checkin\n'
        '诊断环境：telegram-checkin --doctor --browser\n'
        '配置和登录资料保存在系统用户数据目录；用 --home 路径自定义。\n'
        '升级时只替换程序目录；不要删除原数据目录。\n\n'
        '使用说明：https://github.com/ElmaTony/telegram-checkin#readme\n',encoding='utf-8')
    manifest_path = folder / 'NATIVE-MANIFEST.json'
    manifest_path.unlink(missing_ok=True)
    # 非 Windows 打包 tar.gz 时启用 dereference=True，清单遍历必须同步跟随目录符号链接以确保严格一致
    follow_symlinks = not target.startswith('windows')
    archive_files = _iter_archive_files(folder, follow_symlinks=follow_symlinks)
    files = {p.relative_to(folder).as_posix(): _sha256_path(p) for p in archive_files}
    manifest_path.write_text(json.dumps(
        {'version':version,'target':target,'commit':commit,'dirty':dirty,'sha256':files},ensure_ascii=False,indent=2),encoding='utf-8')
    output = ROOT/'dist';output.mkdir(exist_ok=True)
    basename = 'telegram-checkin-v'+version+'-'+target
    if target.startswith('windows'):
        archive = output/(basename+'.zip')
        tmp_archive = archive.with_name('.tmp-' + archive.name)
        try:
            with ZipFile(tmp_archive,'w',compression=ZIP_DEFLATED) as z:
                for p in [*archive_files, manifest_path]:
                    z.write(p, basename+'/'+p.relative_to(folder).as_posix())
            os.replace(tmp_archive, archive)
        finally:
            tmp_archive.unlink(missing_ok=True)
    else:
        archive = output/(basename+'.tar.gz')
        tmp_archive = archive.with_name('.tmp-' + archive.name)
        try:
            # Dereference PyInstaller shared-library/framework symlinks so updater _safe_extract_archive accepts every member cleanly.
            with tarfile.open(tmp_archive,'w:gz',dereference=True) as t:
                t.add(folder,arcname=basename,filter=lambda m: None if Path(m.name).name in ('.DS_Store',) or Path(m.name).name.startswith('._') else m)
            os.replace(tmp_archive, archive)
        finally:
            tmp_archive.unlink(missing_ok=True)
    sha_path = archive.with_name(archive.name+'.sha256')
    tmp_sha = sha_path.with_name('.tmp-' + sha_path.name)
    tmp_sha.write_text(_sha256_path(archive)+'  '+archive.name+'\n',encoding='ascii')
    os.replace(tmp_sha, sha_path)
    if not dirty:
        validate_artifact(archive, version, target, commit)
    return archive


if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-dirty',action='store_true')
    args=parser.parse_args()
    print(build(args.allow_dirty))
