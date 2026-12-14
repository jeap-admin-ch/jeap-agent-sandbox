"""Validated host credential imports selected by an external preset."""
import base64
import errno
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import secrets
import stat
import subprocess
import sys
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
        host = parsed.hostname.lower()
        if ':' in host:
            host = f'[{host}]'
        return f'https://{host}' + (f':{port}' if port and port != 443 else '')
    except (TypeError, ValueError, AttributeError):
        raise ValueError('Credential origin must be an HTTPS origin') from None


def same_origin(value, target):
    """Leniently compare scheme, host and port; unparsable values never match."""
    try:
        parsed, expected = urlsplit(value), urlsplit(target)
        defaults = {'https': 443, 'http': 80}
        return bool(parsed.hostname) and (
            (parsed.scheme.lower(), parsed.hostname.lower(), parsed.port or defaults.get(parsed.scheme.lower()))
            == (expected.scheme, expected.hostname, expected.port or defaults.get(expected.scheme)))
    except (TypeError, ValueError, AttributeError):
        return False


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def host_path(value):
    if not isinstance(value, str) or not value or '\n' in value or '\r' in value:
        raise ValueError('Credential source paths must be non-empty strings')
    try:
        path = Path(value).expanduser()
    except RuntimeError:
        raise ValueError('Credential source home directory cannot be resolved') from None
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
        if not isinstance(kind, str) or kind not in extras or not set(record) <= common | extras[kind]:
            raise ValueError('Unsupported gateway credential kind or fields')
        if not matches(FEATURE, record.get('feature')) or not matches(VARIABLE, record.get('variable')):
            raise ValueError('Gateway credentials require a valid feature and environment variable')
        if kind != 'gh_account':
            host_path(record.get('path'))
        if not re.fullmatch(r'[A-Z][A-Z0-9_]*_(?:TOKEN|PAT|BASIC_AUTH)', record['variable']):
            raise ValueError('Gateway credential variable must end in _TOKEN, _PAT or _BASIC_AUTH')
        target = origin(record.get('origin')) if kind != 'curlrc' or 'origin' in record else None
        if kind == 'gh_account' and target != 'https://github.com':
            raise ValueError('gh_account origin must be https://github.com')
        if kind == 'json_entry':
            if 'user_field' in record and record.get('encoding') != 'basic':
                raise ValueError('user_field requires basic encoding')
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
        if not isinstance(record, dict) or not matches(FEATURE, record.get('feature')):
            raise ValueError('Feature-auth entries require a valid feature')
        kind = record.get('kind')
        if kind == 'kubeconfig':
            if set(record) - {'filename'} != {'kind', 'feature', 'path', 'origin'}:
                raise ValueError('kubeconfig import requires kind, feature, path and origin')
            if 'filename' in record and not matches(re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}'), record['filename']):
                raise ValueError('Kubeconfig filename must be a plain file name')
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
        data = json.loads(content)
        if data is None:
            raise ValueError()
        return data
    except (UnicodeDecodeError, ValueError):
        raise ValueError(f'Credential source must contain valid JSON: {path}') from None


def uncomment(text):
    return re.sub(r'(^|\s)#.*$', '', text).strip()


def yaml_scalar(value):
    value = uncomment(value)
    if len(value) > 1 and value[0] == value[-1] and value[0] in '"\'':
        value = value[1:-1]
    return value


def proxy_managed(root, feature):
    """Read environment.proxyManaged as flow or block list without adding a YAML runtime dependency."""
    path = root / f'extensions/features/{feature}/spec.yaml'
    try:
        lines = path.read_text().splitlines()
    except OSError:
        raise ValueError(f'Credential feature is not installed: {feature}') from None
    found, in_environment, number = [], False, 0
    while number < len(lines):
        line = lines[number]
        number += 1
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_environment = re.match(r'^environment:\s*(#.*)?$', line) is not None
            continue
        match = re.match(r'^(\s*)proxyManaged:\s*(.*)$', line) if in_environment else None
        if not match:
            continue
        value = uncomment(match.group(2))
        if value.startswith('['):
            while ']' not in value and number < len(lines):
                value += ' ' + uncomment(lines[number])
                number += 1
            if ']' in value:
                found += [yaml_scalar(item) for item in value[1:value.index(']')].split(',') if item.strip()]
        elif not value:
            while number < len(lines):
                nested = lines[number]
                space = len(nested) - len(nested.lstrip())
                if nested.strip() and not nested.lstrip().startswith('#'):
                    if space < indent or (space == indent and not nested.lstrip().startswith('-')):
                        break
                    item = re.match(r'^\s*-\s*(.+)$', nested)
                    if item:
                        found.append(yaml_scalar(item.group(1)))
                number += 1
    return {item for item in found if VARIABLE.fullmatch(item)}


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
        entry = optional_entry(entries, target)
        if entry is None:
            return None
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
        if not isinstance(data, dict):
            raise ValueError()
        if record['entry'] not in data:
            return None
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
    """A missing gh, login or matching account is optional; ambiguous or unreadable selections are not."""
    gh = shutil.which('gh', path=env.get('PATH'))
    if not gh:
        return None
    clean = dict(env)
    for name in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN'):
        clean.pop(name, None)
    try:
        status = subprocess.run([gh, 'auth', 'status', '--hostname', 'github.com'],
                                env=clean, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    accounts = re.findall(r'Logged in to github\.com (?:account|as) (\S+)',
                          status.stdout + status.stderr)
    if 'suffix' in record:
        matches = [account for account in accounts if account.endswith(record['suffix'])]
    else:
        matches = [account for account in accounts if not account.endswith(record['exclude_suffix'])]
    if not matches:
        return None
    if len(matches) > 1:
        raise ValueError(f'Several host gh accounts match the {record["variable"]} selector; '
                         'make suffix or exclude_suffix more specific or set the variable explicitly')
    try:
        result = subprocess.run([gh, 'auth', 'token', '--hostname', 'github.com', '--user', matches[0]],
                                env=clean, capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            if 'unknown flag: --user' in result.stderr:
                print('Host gh lacks account selection (--user). Upgrade gh to import this login.', file=sys.stderr)
                return None
            raise ValueError()
        return token(result.stdout.strip())
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ValueError(f'Cannot read the token of the selected host gh account for {record["variable"]}; '
                         'contents withheld') from None


def optional_entry(entries, target):
    """A missing selection is optional; malformed registries and invalid or ambiguous matches are not."""
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError()
    # Unrelated entries (other hosts, paths below other hosts, plain HTTP) are not validated.
    matches = [entry for entry in entries if same_origin(entry.get('baseUrl'), target)]
    if len(matches) > 1 or any(origin(entry['baseUrl']) != target for entry in matches):
        raise ValueError()
    return matches[0] if matches else None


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
        entry = optional_entry(entries, target)
        if entry is None:
            return None
        if 'token' in entry:
            return token(entry['token'])
        context_name = entry['cliContext']
        config = host_path(entry['cliConfig']) if 'cliConfig' in entry else path.parent / 'config'
        data = json_data(config)
        if data is None:
            return None
        context = unique(data['contexts'], 'name', context_name)
        server = context['server']
        if origin(server if '://' in server else 'https://' + server) != target:
            raise ValueError()
        configured = unique(data['servers'], 'server', context['server'])
        if any(configured.get(flag) not in (None, False) for flag in ('insecure', 'plain-text', 'core')):
            raise ValueError()
        user = unique(data['users'], 'name', context['user'])
        return token(user['auth-token']) if 'auth-token' in user else None
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'No valid ArgoCD token or CLI session for {target}; contents withheld') from None


@contextmanager
def private_directory(path, base):
    """Pin each directory below the trusted base without following links, even during concurrent changes."""
    path, base = Path(path).absolute(), Path(base).absolute()
    try:
        relative = path.relative_to(base)
    except ValueError:
        raise ValueError(f'Credential destination must be below {base}') from None
    if '..' in relative.parts:
        raise ValueError('Credential destination must not contain parent traversal')
    descriptor = None
    try:
        # The base may legitimately be reached through symlinks (e.g. /home -> var/home).
        trusted = os.path.realpath(base)
        os.makedirs(trusted, mode=0o700, exist_ok=True)
        descriptor = os.open(trusted, os.O_RDONLY | os.O_DIRECTORY)
        for part in relative.parts:
            try:
                os.mkdir(part, mode=0o700, dir_fd=descriptor)
            except FileExistsError:
                pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        raise ValueError(f'Unsafe or inaccessible credential destination: {path}') from None
    try:
        yield descriptor
    finally:
        if descriptor is not None:
            os.close(descriptor)


def atomic_write_at(directory, name, content):
    temporary = '.host-import-' + secrets.token_hex(16)
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=directory)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            output.write(content)
        # Replace the directory entry, never open/chmod a potentially swapped target.
        os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def atomic_write(path, content, base):
    with private_directory(path.parent, base) as directory:
        atomic_write_at(directory, path.name, content)


def kubeconfig(record):
    path = host_path(record['path'])
    data = json_data(path)
    if data is None:
        return None
    target = origin(record['origin'])
    try:
        if not isinstance(data, dict):
            raise ValueError()
        if data is None:
            return None
        context = unique(data['contexts'], 'name', data['current-context'])
        cluster = unique(data['clusters'], 'name', context['context']['cluster'])
        user = unique(data['users'], 'name', context['context']['user'])
        details = cluster['cluster']
        if 'certificate-authority' in details:
            raise ValueError('external CA file')
        if origin(details['server']) != target or details.get('insecure-skip-tls-verify') not in (None, False):
            raise ValueError()
        if set(user['user']) != {'token'}:
            raise ValueError()
        result = {
            'apiVersion': 'v1',
            'kind': 'Config',
            'current-context': context['name'],
            'contexts': [{'name': context['name'], 'context': {
                key: context['context'][key] for key in ('cluster', 'user', 'namespace') if key in context['context']
            }}],
            'clusters': [{'name': cluster['name'], 'cluster': {
                key: details[key] for key in ('server', 'certificate-authority-data') if key in details
            }}],
            'users': [{'name': user['name'], 'user': {'token': token(user['user']['token'])}}],
        }
        return (json.dumps(result, indent=2) + '\n').encode()
    except (KeyError, TypeError, ValueError):
        raise ValueError(f'Kubeconfig must contain one token context for {target} with verified TLS and embedded certificate-authority-data instead of CA file references; contents withheld') from None


def expiry(data):
    try:
        value = data['expiresAt']
        for suffix in ('Z', 'UTC'):
            if value.endswith(suffix):
                value = value[:-len(suffix)] + '+00:00'
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (KeyError, TypeError, AttributeError, ValueError):
        return None


def cached_entry(directory, name):
    """Read an existing cache entry without following links; invalid entries count as absent."""
    try:
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError as error:
        if error.errno in (errno.ENOENT, errno.ELOOP):
            return None, None
        raise
    try:
        with os.fdopen(descriptor, 'rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                return None, None
            content = source.read(MAX_FILE + 1)
        data = json.loads(content)
        return content, expiry(data) if isinstance(data, dict) else None
    except (ValueError, UnicodeDecodeError):
        return None, None


def import_aws_cache(destination, start_url, base):
    source = Path.home() / '.aws/sso/cache'
    if not source.is_dir() or source.is_symlink():
        return
    imported = {}
    expected = urlsplit(start_url)

    def portal(data):
        url = data.get('startUrl') if isinstance(data, dict) else None
        try:
            cached = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            return False
        return bool(cached) and ((cached.scheme, cached.netloc, cached.path.rstrip('/'))
                                 == (expected.scheme, expected.netloc, expected.path.rstrip('/')))

    for path in source.iterdir():
        if not re.fullmatch(r'[0-9a-f]{40}\.json', path.name):
            continue
        # Files of other portals, or ones the AWS CLI is still writing, are skipped
        # without validation; only the configured portal's files must be private.
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE:
                continue
            if not portal(json.loads(path.read_bytes())):
                continue
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        data = json_data(path)
        if portal(data):
            imported[path.name] = ((json.dumps(data, indent=2) + '\n').encode(), expiry(data))
    if not imported:
        return
    # Cache files are never deleted: a sandbox login may have renewed one since
    # a previous import, even if its host source has disappeared.
    with private_directory(destination, base) as cache_dir:
        for name, (content, expires) in imported.items():
            existing, existing_expires = cached_entry(cache_dir, name)
            if existing != content and (existing_expires is None
                                        or (expires is not None and expires > existing_expires)):
                atomic_write_at(cache_dir, name, content)
            # Otherwise a sandbox login (e.g. `aws sso login`) holds a token valid at least as long.


def prepare(root, state, env, settings):
    configured = settings.get('host_credentials') or {}
    for record in configured.get('gateway', []):
        variable = record['variable']
        if variable not in proxy_managed(root, record['feature']):
            raise ValueError(f'{variable} is not proxyManaged by feature {record["feature"]}')
        if env.get(variable):
            continue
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
        elif record['kind'] == 'gh_account':
            print(f'No matching host gh login available for {variable}.', file=sys.stderr)
    for record in configured.get('feature_auth', []):
        destination = state / f'features/{record["feature"]}/auth'
        if record['kind'] == 'kubeconfig':
            content = kubeconfig(record)
            if content:
                atomic_write(destination / 'kube' / record.get('filename', 'agents-dev.config'), content, state)
        else:
            if not settings.get('aws_sso'):
                raise ValueError('aws_sso_cache import requires aws_sso settings')
            import_aws_cache(destination / 'sso/cache', settings['aws_sso']['start_url'], state)
