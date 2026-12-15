"""Delete uploaded source and portable packages from superseded GitHub Releases while preserving release notes."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.publish_release import PACKAGE_NAME, api_request, credential, git


def resolve_repository():
    match = re.fullmatch(r'https://github\.com/([\w.-]+/[\w.-]+?)(?:\.git)?', git('remote', 'get-url', 'origin'))
    if not match:
        raise RuntimeError('origin 必须指向明确的 GitHub HTTPS 仓库')
    return match[1]


def make_github_api(token):
    def api(method, url, data=None, content_type='application/json'):
        req = api_request(
            method,
            url,
            data,
            {
                'Authorization': 'Bearer ' + token,
                'Accept': 'application/vnd.github+json',
                'Content-Type': content_type,
                'User-Agent': 'telegram-checkin-prune-releases',
                'X-GitHub-Api-Version': '2022-11-28',
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                raw = response.read()
                if not raw:
                    return None
                return json.loads(raw.decode('utf-8'))
        except urllib.error.HTTPError as error:
            if error.code == 404 and method == 'DELETE':
                return {'already_deleted': True}
            detail = ''
            try:
                detail = error.read().decode('utf-8', 'replace').strip()
            except Exception:
                detail = ''
            suffix = f': {detail[:400]}' if detail else ''
            raise RuntimeError(f'GitHub API HTTP {error.code}（{method} {url}）{suffix}') from None

    return api


def list_all_releases(api, base):
    items = []
    page = 1
    while True:
        batch = api('GET', f'{base}/releases?per_page=100&page={page}')
        if not isinstance(batch, list) or not batch:
            break
        items.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return items


def _semver_key(tag_name):
    match = re.fullmatch(r'v?(\d+)\.(\d+)\.(\d+)', str(tag_name or '').strip())
    if not match:
        return (0, 0, 0, 0)
    return (1, int(match[1]), int(match[2]), int(match[3]))


def plan_prune(releases, *, keep_tags=None, keep_latest=1, only_matching_packages=False):
    published = [r for r in releases if isinstance(r, dict) and not r.get('draft')]
    if keep_tags is not None:
        keep_set = {str(t).strip() for t in keep_tags if str(t).strip()}
        if not keep_set:
            raise ValueError('keep_tags 不能为空')
        present_tags = {str(r.get('tag_name') or '') for r in published}
        missing = sorted(keep_set - present_tags)
        if missing:
            raise RuntimeError(f'指定的保留版本在远端不存在或仍为草稿：{", ".join(missing)}')
    else:
        if keep_latest < 0:
            raise ValueError('keep_latest 不能为负数')
        ordered = sorted(
            published,
            key=lambda r: (_semver_key(r.get('tag_name')), str(r.get('created_at') or '')),
            reverse=True,
        )
        keep_set = {str(r.get('tag_name') or '') for r in ordered[:keep_latest] if r.get('tag_name')}

    to_delete = []
    preserved = []
    for rel in published:
        tag = str(rel.get('tag_name') or '')
        assets = [a for a in (rel.get('assets') or []) if isinstance(a, dict)]
        if tag in keep_set:
            preserved.append({'tag': tag, 'assets': len(assets), 'has_body': bool(str(rel.get('body') or '').strip())})
            continue
        matched_assets = [
            a for a in assets
            if (not only_matching_packages or PACKAGE_NAME.fullmatch(str(a.get('name') or '')))
        ]
        for asset in matched_assets:
            to_delete.append({
                'tag': tag,
                'release_id': rel.get('id'),
                'asset_id': asset['id'],
                'name': asset['name'],
                'size': asset.get('size', 0),
            })
    return {
        'keep_tags': sorted(keep_set),
        'preserved': preserved,
        'target_tags': sorted({item['tag'] for item in to_delete}),
        'delete_assets': to_delete,
    }


def delete_asset_with_retry(api, base, asset_id):
    url = f'{base}/releases/assets/{asset_id}'
    try:
        api('DELETE', url)
    except Exception:
        api('DELETE', url)


def prune_releases(api, base, *, keep_tags=None, keep_latest=1, apply=False, only_matching_packages=False, max_workers=4):
    releases = list_all_releases(api, base)
    plan = plan_prune(
        releases,
        keep_tags=keep_tags,
        keep_latest=keep_latest,
        only_matching_packages=only_matching_packages,
    )
    deleted_count = 0
    if apply and plan['delete_assets']:
        with ThreadPoolExecutor(max_workers=max(1, int(max_workers))) as pool:
            tasks = [
                pool.submit(delete_asset_with_retry, api, base, item['asset_id'])
                for item in plan['delete_assets']
            ]
            for task in as_completed(tasks):
                task.result()
                deleted_count += 1
        refreshed = list_all_releases(api, base)
        by_tag = {str(r.get('tag_name') or ''): r for r in refreshed if isinstance(r, dict) and not r.get('draft')}
        leftover = []
        for tag in plan['target_tags']:
            rel = by_tag.get(tag)
            if rel is None:
                raise RuntimeError(f'复查失败：发行版 {tag} 意外消失')
            rem_assets = [
                a.get('name') for a in (rel.get('assets') or [])
                if not only_matching_packages or PACKAGE_NAME.fullmatch(str(a.get('name') or ''))
            ]
            if rem_assets:
                leftover.append(f'{tag}: {rem_assets}')
        if leftover:
            raise RuntimeError('部分旧版附件删除后仍残留：' + '; '.join(leftover))
        for item in plan['preserved']:
            rel = by_tag.get(item['tag'])
            if rel is None or len(rel.get('assets') or []) != item['assets']:
                raise RuntimeError(f'复查失败：保留版本 {item["tag"]} 的附件数量发生非预期变化')
    return {
        'apply': bool(apply),
        'keep_tags': plan['keep_tags'],
        'preserved': plan['preserved'],
        'target_release_count': len(plan['target_tags']),
        'delete_asset_count': len(plan['delete_assets']),
        'deleted_count': deleted_count,
        'sample_targets': plan['target_tags'][:10],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keep-tags', help='逗号分隔的保留附件标签（例如 v1.9.0 或 v1.11.0）')
    parser.add_argument('--keep-latest', type=int, default=1, help='未传 --keep-tags 时保留最新 N 个正式版附件（默认 1）')
    parser.add_argument('--matching-only', action='store_true', help='仅删除匹配发行包命名规则的附件')
    parser.add_argument('--apply', action='store_true', help='实际执行远端删除（默认仅预览清单）')
    args = parser.parse_args()

    keep_tags = [t.strip() for t in args.keep_tags.split(',') if t.strip()] if args.keep_tags else None
    repository = resolve_repository()
    base = f'https://api.github.com/repos/{repository}'
    api = make_github_api(credential())
    result = prune_releases(
        api,
        base,
        keep_tags=keep_tags,
        keep_latest=args.keep_latest,
        apply=args.apply,
        only_matching_packages=args.matching_only,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
