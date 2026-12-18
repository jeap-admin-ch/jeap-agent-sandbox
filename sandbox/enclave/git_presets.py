"""Resolve Git releases to pins and report updates; Enclave installs features."""
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import tempfile
import time
import hashlib
import sys
from urllib.parse import urlsplit

import foreground


def git_source(value):
    if not isinstance(value, dict) or not {'git', 'ref', 'path'} <= set(value) or set(value) - {'git', 'ref', 'path', 'tag'}:
        raise ValueError('Git sources require git, ref and path (and optionally a resolved tag)')
    remote, commit, path = (value[key] for key in ('git', 'ref', 'path'))
    if not isinstance(commit, str) or not (is_commit(commit) or release_version(commit)):
        raise ValueError('Git ref must be a full 40-character commit SHA or a semantic version tag (vX.Y.Z or sandbox-vX.Y.Z)')
    if 'tag' in value and (not is_commit(commit) or not release_version(value['tag'])):
        raise ValueError('A saved tag requires a resolved commit and a semantic version tag (vX.Y.Z or sandbox-vX.Y.Z)')
    if (not isinstance(path, str) or not path or '\\' in path
            or PurePosixPath(path).is_absolute() or '..' in PurePosixPath(path).parts
            or path == '.' or any(ord(c) < 32 for c in path)):
        raise ValueError('Git path must stay inside the repository')
    if not isinstance(remote, str) or not remote or remote.startswith('-') or any(ord(c) < 32 for c in remote):
        raise ValueError('Invalid Git repository source')
    candidate = Path(remote).expanduser()
    if candidate.is_dir():
        remote = str(candidate.resolve())
    elif re.fullmatch(r'[^/@:]+@[^/:]+:.+', remote):
        pass  # SCP-style SSH clone URL.
    else:
        url = urlsplit(remote)
        if url.scheme in ('http', 'git'):
            # Tags are resolved over this transport; unauthenticated ones allow tag redirection.
            raise ValueError('Git repositories must use https://, ssh:// or SCP-style SSH, not ' + url.scheme + '://')
        if url.scheme not in ('https', 'ssh') or not url.hostname:
            raise ValueError('Use a full Git clone URL or an existing local repository')
        if url.password or (url.scheme == 'https' and url.username):
            raise ValueError('Use a Git credential helper, not credentials embedded in the URL')
    result = {'git': remote, 'ref': commit.lower() if is_commit(commit) else commit, 'path': str(PurePosixPath(path))}
    if 'tag' in value:
        result['tag'] = value['tag']
    return result


def read_git_preset(value):
    source = resolve_source(value)
    env = git_environment()
    with tempfile.TemporaryDirectory(prefix='jeap-preset-') as directory:
        command = ['git', '-C', directory, '-c', 'core.hooksPath=/dev/null']
        subprocess.run([*command, 'init', '--quiet'], check=True, env=env, timeout=30,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run([*command, 'fetch', '--quiet', '--no-tags', '--depth=1', '--',
                        source['git'], source['ref']], check=True, env=env, timeout=120,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        resolved = subprocess.check_output([*command, 'rev-parse', 'FETCH_HEAD^{commit}'],
                                           env=env, text=True, timeout=30).strip()
        if resolved != source['ref']:
            raise ValueError('Fetched preset commit does not match the requested pin')
        entry = subprocess.check_output([*command, 'ls-tree', source['ref'], '--', source['path']],
                                        env=env, text=True, timeout=30)
        if not entry.startswith(('100644 blob ', '100755 blob ')):
            raise ValueError('Git preset must be a regular JSON file, not a symlink or directory')
        raw = subprocess.check_output([*command, 'show', source['ref'] + ':' + source['path']],
                                      env=env, timeout=30)
        if len(raw) > 1024 * 1024:
            raise ValueError('Git preset exceeds 1 MiB')
        data = json.loads(raw)
    # Resolve feature paths from the preset directory in the SAME commit. No
    # working tree or feature cache is maintained here; Enclave handles those.
    records = data if isinstance(data, list) else [data]
    for record in records:
        if not isinstance(record, dict) or 'extensions' not in record:
            continue  # The normal preset validator reports the type error.
        if not isinstance(record['extensions'], dict):
            raise ValueError('extensions must map names to repository-relative feature paths')
        extensions = {}
        for name, path in record['extensions'].items():
            if not isinstance(path, str) or not path or PurePosixPath(path).is_absolute():
                raise ValueError('Git preset extensions must be relative paths in the same repository')
            relative = posixpath.normpath(str(PurePosixPath(source['path']).parent / path))
            extensions[name] = git_source({**source, 'path': relative})
        record['extensions'] = extensions
    return data


def is_commit(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-fA-F]{40}', value) is not None


def semver(value):
    """SemVer precedence key; optional v prefix, build metadata has no precedence."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'
                         r'(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?'
                         r'(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?', value)
    if not match:
        return None
    pre = match[4]
    parts = pre.split('.') if pre else []
    if any(part.isdigit() and len(part) > 1 and part.startswith('0') for part in parts):
        return None
    return (*map(int, match.group(1, 2, 3)), not bool(pre),
            tuple((0, int(part)) if part.isdigit() else (1, part) for part in parts))


def release_version(tag):
    """Accept ordinary SemVer tags and the separate sandbox release namespace."""
    return semver(tag.removeprefix('sandbox-')) if isinstance(tag, str) else None


def tag_namespace(tag):
    return 'sandbox' if tag and tag.startswith('sandbox-') else 'default'


GIT_PROTOCOLS = 'https:ssh:file'


def git_environment():
    # Git also applies this protocol list to redirects: https:// cannot fall back to http://.
    env = dict(os.environ, GIT_TERMINAL_PROMPT='0', GCM_INTERACTIVE='Never', GIT_ALLOW_PROTOCOL=GIT_PROTOCOLS)
    for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
                'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES'):
        env.pop(key, None)
    return env


def remote_tags(remote, timeout=10):
    """Discover lightweight and annotated tags, preferring the peeled commit."""
    output = subprocess.check_output(['git', '-c', 'core.hooksPath=/dev/null',
                                      'ls-remote', '--tags', '--', remote],
                                     env=git_environment(), text=True, timeout=timeout,
                                     stderr=subprocess.PIPE)
    tags, peeled = {}, {}
    for line in output.splitlines():
        fields = line.split('\t', 1)
        if len(fields) != 2 or not is_commit(fields[0]) or not fields[1].startswith('refs/tags/'):
            continue
        name = fields[1][10:]
        target = peeled if name.endswith('^{}') else tags
        name = name.removesuffix('^{}')
        if release_version(name):
            target[name] = fields[0].lower()
    tags.update(peeled)
    return tags


def resolve_source(value):
    source = git_source(value)
    if is_commit(source['ref']):
        return source
    tag = source['ref']
    commit = remote_tags(source['git']).get(tag)
    if not commit:
        raise ValueError(f'No semantic version tag {tag} found in Git repository')
    return {**source, 'ref': commit, 'tag': tag}


def check_updates(root, force=False, candidates=None):
    """Inform only; never fetch/install new content or change saved pins."""
    state_path = root / 'preset-state.json'
    if not state_path.exists():
        return ['No saved Git presets or features to check.'] if force else []
    state = json.loads(state_path.read_text())
    sources = [value for value in state.get('sources', []) if isinstance(value, dict)]
    sources += list(state.get('git_features', {}).values())
    # Preset and bundled features share a release, so report it once.
    selections = {}
    for value in sources:
        source = git_source(value)
        selections.setdefault((source['git'], source['ref'], source.get('tag')), source)
    cache_path = root / 'release-check.json'
    try:
        cache = json.loads(cache_path.read_text())
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    messages = []
    queried = set()
    deadline = time.monotonic() + (30 if force else 5)
    for (remote, commit, selected), source in selections.items():
        key = hashlib.sha256(remote.encode()).hexdigest()
        entry = cache.get(key, {})
        if not isinstance(entry, dict) or not isinstance(entry.get('checked', 0), (int, float)):
            entry = {}
        now = time.time()
        if (force and remote not in queried) or not 0 <= now - entry.get('checked', 0) < 86400:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if force:
                    messages.append(f'Update check deferred: {source["path"]} (time budget exceeded).')
                continue
            try:
                entry = {'checked': now, 'tags': remote_tags(remote, timeout=min(10, remaining))}
            except (OSError, subprocess.SubprocessError):
                entry = {'checked': now, 'error': True}
            cache[key] = entry
            queried.add(remote)
        if entry.get('error'):
            if force:
                messages.append(f'Update check unavailable: {source["path"]}; check Git access. Installed pin is unchanged.')
            continue
        tags = entry.get('tags', {})
        if not isinstance(tags, dict):
            tags = {}
        tags = {tag: sha for tag, sha in tags.items() if release_version(tag) and is_commit(sha)}
        if selected and tags.get(selected) != commit:
            status = 'moved' if selected in tags else 'missing'
            messages.append(f'Release tag {selected} is {status}: {source["path"]}. Keeping installed commit {commit[:12]}.')
            continue
        matching = [tag for tag, sha in tags.items() if sha == commit]
        if not selected and len({tag_namespace(tag) for tag in matching}) > 1:
            messages.append(f'{source["path"]}: commit has tags in multiple release namespaces; '
                            'select an explicit release tag to track updates.')
            continue
        current = selected or max(matching, key=release_version, default=None)
        stable = [tag for tag in tags if release_version(tag)[3]
                  and tag_namespace(tag) == tag_namespace(current)]
        latest = max(stable, key=release_version, default=None)
        if current and latest and release_version(latest) > release_version(current):
            major = ' (major version)' if release_version(latest)[0] > release_version(current)[0] else ''
            if candidates is not None:
                candidates.append({'git': remote, 'ref': commit, 'tag': latest, 'commit': tags[latest], 'source_tag': selected})
            messages.append(f'Update available: {source["path"]}: {current} -> {latest}{major}. '
                            'Select the new tag with init to update the preset and its features.')
        elif force:
            messages.append(f'{source["path"]}: {current or commit[:12]} — '
                            + ('no newer stable release.' if current else 'commit has no semantic version tag; select a release tag to track updates.'))
    temporary = None
    try:
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='w', dir=root, delete=False) as output:
            json.dump(cache, output)
            temporary = Path(output.name)
        temporary.replace(cache_path)
    except OSError:
        pass  # Discovery/cache failures must never prevent a session start.
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return messages or (['No saved Git presets or features to check.'] if force else [])


def notify_updates(root, force=False):
    try:
        for message in check_updates(root, force=force):
            print(message, file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        if force:
            print('Update check unavailable; check the saved preset configuration.', file=sys.stderr)


def offer_updates(root, apply):
    """Ask before updating saved Git presets; discovery never authorizes a write."""
    if not foreground.can_prompt() or os.environ.get('JEAP_CHECK_UPDATES', '1') == '0':
        return False
    candidates = []
    try:
        messages = check_updates(root, candidates=candidates)
        state = json.loads((root / 'preset-state.json').read_text())
        sources = state.get('sources', [])
        updates = {(item['git'], item['ref'], item.get('source_tag')): item for item in candidates}
        selected = [value for value in sources if isinstance(value, dict)
                    and (value['git'], value['ref'], value.get('tag')) in updates]
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False
    for message in messages:
        print(message, file=sys.stderr)
    if not selected:
        return False  # Standalone feature declarations must be changed in their owning preset.
    for value in selected:
        print(f"Ready to update: {value['path']} -> {updates[(value['git'], value['ref'], value.get('tag'))]['tag']}", file=sys.stderr)
    if not foreground.can_prompt():
        return False
    print('Update these presets and their bundled features now? [y/N] ', end='', file=sys.stderr, flush=True)
    try:
        accepted = input().strip().lower() in ('y', 'yes')
    except EOFError:
        accepted = False
    if not accepted:
        print('Keeping the installed versions.', file=sys.stderr)
        return False
    # Recheck the exact release shown before consent, without silently accepting
    # a tag moved since discovery. Errors after consent abort session startup.
    tags = {remote: remote_tags(remote) for remote in dict.fromkeys(value['git'] for value in selected)}
    replacement = []
    for value in sources:
        update = updates.get((value['git'], value['ref'], value.get('tag'))) if isinstance(value, dict) else None
        if update:
            if tags[value['git']].get(update['tag']) != update['commit']:
                raise ValueError(f"Release tag {update['tag']} changed since the update notice; run check-updates again")
            value = {**value, 'ref': update['commit'], 'tag': update['tag']}
        replacement.append(value)
    if json.loads((root / 'preset-state.json').read_text()) != state:
        raise ValueError('Preset configuration changed during confirmation; start again')
    apply(replacement)
    print('Update complete. Starting a new session with the updated configuration.', file=sys.stderr)
    return True
