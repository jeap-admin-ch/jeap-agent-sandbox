"""Validated host credential imports selected by an external preset."""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit


VARIABLE = re.compile(r'[A-Z][A-Z0-9_]*')
FEATURE = re.compile(r'[a-z][a-z0-9-]*')
MAX_FILE = 4 << 20


def origin(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ('', '/')):
            raise ValueError()
        port = parsed.port
        return f'https://{parsed.hostname.lower()}' + (f':{port}' if port and port != 443 else '')
    except (TypeError, ValueError):
        raise ValueError('Credential origin must be an HTTPS origin') from None


def host_path(value):
    if not isinstance(value, str) or not value or '\n' in value or '\r' in value:
        raise ValueError('Credential source paths must be non-empty strings')
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError('Credential source paths must be absolute or start with ~/')
    return path


def validate(settings):
    if not isinstance(settings, dict) or not set(settings) <= {'gateway', 'feature_auth'}:
        raise ValueError('host_credentials must contain only gateway and feature_auth lists')
    for key in ('gateway', 'feature_auth'):
        if not isinstance(settings.get(key, []), list):
            raise ValueError(f'host_credentials.{key} must be a list')
    for record in settings.get('gateway', []):
        if not isinstance(record, dict):
            raise ValueError('Gateway credential entries must be objects')
        kind = record.get('kind')
        common = {'kind', 'feature', 'variable', 'path', 'origin'}
        extras = {
            'json_entry': {'token_field', 'user_field', 'encoding'},
            'json_map': {'entry', 'token_field'},
            'curlrc': set(),
            'argocd': set(),
            'gh_account': {'suffix', 'exclude_suffix'},
        }
        allowed = common | extras.get(kind, set())
        if kind not in extras or not set(record) <= allowed:
            raise ValueError('Unsupported gateway credential kind or fields')
        if not FEATURE.fullmatch(record.get('feature', '')) or not VARIABLE.fullmatch(record.get('variable', '')):
            raise ValueError('Gateway credentials require a valid feature and environment variable')
        if kind != 'gh_account':
            host_path(record.get('path'))
        origin(record.get('origin'))
        if kind == 'json_entry':
            for field in ('token_field', 'user_field'):
                if field in record and (not isinstance(record[field], str) or not record[field]):
                    raise ValueError(f'{field} must be a non-empty string')
            if record.get('encoding', 'plain') not in ('plain', 'basic'):
                raise ValueError('json_entry encoding must be plain or basic')
            if record.get('encoding') == 'basic' and not record.get('user_field'):
                raise ValueError('basic encoding requires user_field')
        elif kind == 'json_map':
            if not isinstance(record.get('entry'), str) or not record['entry']:
                raise ValueError('json_map requires a non-empty entry')
            if 'token_field' in record and (not isinstance(record['token_field'], str) or not record['token_field']):
                raise ValueError('token_field must be a non-empty string')
        elif kind == 'gh_account':
            if 'path' in record:
                raise ValueError('gh_account does not accept a path')
            selectors = [key for key in ('suffix', 'exclude_suffix') if key in record]
            if len(selectors) != 1 or not isinstance(record[selectors[0]], str) or not record[selectors[0]]:
                raise ValueError('gh_account requires exactly one non-empty suffix or exclude_suffix')
    for record in settings.get('feature_auth', []):
        if not isinstance(record, dict) or not FEATURE.fullmatch(record.get('feature', '')):
            raise ValueError('Feature-auth entries require a valid feature')
        kind = record.get('kind')
        if kind == 'kubeconfig':
            if set(record) != {'kind', 'feature', 'path', 'origin'}:
                raise ValueError('kubeconfig import requires kind, feature, path and origin')
            host_path(record['path'])
            origin(record['origin'])
        elif kind == 'aws_sso_cache':
            if set(record) != {'kind', 'feature'}:
                raise ValueError('aws_sso_cache import requires only kind and feature')
        else:
            raise ValueError('Feature-auth kind must be kubeconfig or aws_sso_cache')
    return settings


def private_bytes(path):
    try:
        info = path.lstat()
        if (path.is_symlink() or not path.is_file() or info.st_mode & 0o077
                or (hasattr(os, 'getuid') and info.st_uid != os.getuid())
                or info.st_size > MAX_FILE):
            raise ValueError()
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise ValueError(f'Credential source must be a private regular file owned by the user: {path}') from None


def json_data(path):
    content = private_bytes(path)
    if content is None:
        return None
    try:
        return json.loads(content)
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f'Credential source must contain valid JSON: {path}') from None


def proxy_managed(root, feature):
    """Read the small proxyManaged subset without adding a YAML runtime dependency."""
    path = root / f'extensions/features/{feature}/spec.yaml'
    try:
        lines = path.read_text().splitlines()
    except OSError:
        raise ValueError(f'Credential feature is not installed: {feature}') from None
    found = []
    for number, line in enumerate(lines):
        match = re.match(r'^(\s*)proxyManaged:\s*(.*)$', line)
        if not match:
            continue
        indent, value = len(match.group(1)), match.group(2).strip()
        if value.startswith('[') and value.endswith(']'):
            found += [item.strip().strip('"\'') for item in value[1:-1].split(',') if item.strip()]
        elif not value:
            for nested in lines[number + 1:]:
                space = len(nested) - len(nested.lstrip())
                if nested.strip() and space <= indent:
                    break
                item = re.match(r'^\s*-\s*([A-Z][A-Z0-9_]*)\s*$', nested)
                if item:
                    found.append(item.group(1))
    return set(found)


def token(value):
    if (not isinstance(value, str) or not value or not value.isascii()
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value)
            or value.startswith('ENCLAVE_SECRET_')):
        raise ValueError('Credential token is invalid; contents withheld')
    return value


def json_entry(record):
    entries = json_data(host_path(record['path']))
    if entries is None:
        return None
    if not isinstance(entries, list):
        raise ValueError('JSON credential source must contain a list of entries')
    target = origin(record['origin'])
    try:
        matches = [entry for entry in entries if isinstance(entry, dict)
                   and origin(entry.get('baseUrl')) == target]
        if len(matches) != 1:
            raise ValueError()
        entry = matches[0]
        value = token(entry[record.get('token_field', 'token')])
        if record.get('encoding', 'plain') == 'basic':
            user = entry[record['user_field']]
            if (not isinstance(user, str) or not user or ':' in user or not user.isascii()
                    or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in user)):
                raise ValueError()
            value = base64.b64encode(f'{user}:{value}'.encode()).decode()
        return value
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'No unique valid credential entry for {target}; contents withheld') from None


def json_map(record):
    data = json_data(host_path(record['path']))
    if data is None:
        return None
    try:
        entry = data[record['entry']]
        if origin(entry['baseUrl']) != origin(record['origin']):
            raise ValueError()
        return token(entry[record.get('token_field', 'token')])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'No valid credential map entry for {record["entry"]}; contents withheld') from None


def curlrc(record):
    content = private_bytes(host_path(record['path']))
    if content is None:
        return None
    try:
        text = content.decode()
        matches = re.findall(r'(?im)^\s*header\s*=\s*["\']Authorization:\s*Bearer\s+([^"\'\s]+)["\']\s*$', text)
        if len(matches) != 1:
            raise ValueError()
        return token(matches[0])
    except (UnicodeDecodeError, ValueError):
        raise ValueError('curlrc must contain one private Authorization Bearer header; contents withheld') from None


def gh_account(record, env):
    gh = shutil.which('gh', path=env.get('PATH'))
    if not gh:
        return None
    clean = dict(env)
    for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN'):
        clean.pop(name, None)
    try:
        status = subprocess.run([gh, 'auth', 'status', '--hostname', 'github.com'],
                                env=clean, capture_output=True, text=True, timeout=15)
        accounts = re.findall(r'Logged in to github\.com (?:account|as) (\S+)',
                              status.stdout + status.stderr)
        if 'suffix' in record:
            matches = [account for account in accounts if account.endswith(record['suffix'])]
        else:
            matches = [account for account in accounts if not account.endswith(record['exclude_suffix'])]
        if len(matches) != 1:
            return None
        result = subprocess.run([gh, 'auth', 'token', '--hostname', 'github.com', '--user', matches[0]],
                                env=clean, capture_output=True, text=True, timeout=15)
        return token(result.stdout.strip()) if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def unique(items, key, value):
    matches = [item for item in items if isinstance(item, dict) and item.get(key) == value]
    if len(matches) != 1:
        raise ValueError()
    return matches[0]


def argocd_token(record):
    path = host_path(record['path'])
    entries = json_data(path)
    if entries is None:
        return None
    target = origin(record['origin'])
    try:
        if not isinstance(entries, list):
            raise ValueError()
        matches = [entry for entry in entries if isinstance(entry, dict)
                   and origin(entry.get('baseUrl')) == target]
        if len(matches) != 1:
            raise ValueError()
        entry = matches[0]
        if 'token' in entry:
            return token(entry['token'])
        context_name = entry['cliContext']
        config = Path(entry.get('cliConfig', path.parent / 'config')).expanduser()
        if not config.is_absolute():
            raise ValueError()
        data = json_data(config)
        context = unique(data['contexts'], 'name', context_name)
        server = context['server']
        if origin(server if '://' in server else 'https://' + server) != target:
            raise ValueError()
        configured = unique(data['servers'], 'server', context['server'])
        if any(configured.get(flag) not in (None, False) for flag in ('insecure', 'plain-text', 'core')):
            raise ValueError()
        user = unique(data['users'], 'name', context['user'])
        return token(user['auth-token'])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'No valid ArgoCD token or CLI session for {target}; contents withheld') from None


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f'Refusing credential destination symlink: {path}')
    with tempfile.NamedTemporaryFile(mode='wb', dir=path.parent, delete=False) as output:
        output.write(content)
    os.replace(output.name, path)
    path.chmod(0o600)


def kubeconfig(record):
    path = host_path(record['path'])
    data = json_data(path)
    if data is None:
        return None
    target = origin(record['origin'])
    try:
        if not isinstance(data, dict):
            raise ValueError()
        context = unique(data['contexts'], 'name', data['current-context'])
        cluster = unique(data['clusters'], 'name', context['context']['cluster'])
        user = unique(data['users'], 'name', context['context']['user'])
        details = cluster['cluster']
        if origin(details['server']) != target or details.get('insecure-skip-tls-verify') not in (None, False):
            raise ValueError()
        if set(user['user']) != {'token'}:
            raise ValueError()
        result = {
            'apiVersion': 'v1',
            'kind': 'Config',
            'current-context': context['name'],
            'contexts': [context],
            'clusters': [cluster],
            'users': [{'name': user['name'], 'user': {'token': token(user['user']['token'])}}],
        }
        return (json.dumps(result, indent=2) + '\n').encode()
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'Kubeconfig must contain one token context for {target} with verified TLS; contents withheld') from None


def import_aws_cache(destination, start_url):
    source = Path.home() / '.aws/sso/cache'
    if not source.is_dir() or source.is_symlink():
        return
    imported = {}
    expected = urlsplit(start_url)
    for path in source.iterdir():
        if not re.fullmatch(r'[0-9a-f]{40}\.json', path.name):
            continue
        data = json_data(path)
        cached = urlsplit(data.get('startUrl', '')) if isinstance(data, dict) else None
        if (cached and (cached.scheme, cached.netloc, cached.path.rstrip('/'))
                == (expected.scheme, expected.netloc, expected.path.rstrip('/'))):
            imported[path.name] = (json.dumps(data, indent=2) + '\n').encode()
    if not imported:
        return
    inventory = destination.parent / '.host-sso-imports.json'
    previous = json_data(inventory) if inventory.exists() else []
    if not isinstance(previous, list) or not all(isinstance(name, str) for name in previous):
        raise ValueError('Invalid AWS host-import inventory')
    destination.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in previous:
        if name not in imported:
            path = destination / name
            if path.is_file() and not path.is_symlink():
                path.unlink()
    for name, content in imported.items():
        atomic_write(destination / name, content)
    atomic_write(inventory, (json.dumps(sorted(imported), indent=2) + '\n').encode())


def prepare(root, state, env, settings):
    configured = settings.get('host_credentials') or {}
    for record in configured.get('gateway', []):
        variable = record['variable']
        if env.get(variable):
            continue
        if variable not in proxy_managed(root, record['feature']):
            raise ValueError(f'{variable} is not proxyManaged by feature {record["feature"]}')
        resolvers = {
            'json_entry': lambda: json_entry(record),
            'json_map': lambda: json_map(record),
            'curlrc': lambda: curlrc(record),
            'argocd': lambda: argocd_token(record),
            'gh_account': lambda: gh_account(record, env),
        }
        value = resolvers[record['kind']]()
        if value:
            env[variable] = value
    for record in configured.get('feature_auth', []):
        destination = state / f'features/{record["feature"]}/auth'
        if record['kind'] == 'kubeconfig':
            content = kubeconfig(record)
            if content:
                atomic_write(destination / 'kube/agents-dev.config', content)
        elif settings.get('aws_sso'):
            import_aws_cache(destination / 'sso/cache', settings['aws_sso']['start_url'])
