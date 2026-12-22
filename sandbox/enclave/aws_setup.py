"""Import explicitly selected SSO profile metadata, never host AWS credentials."""
import configparser
import io
import os
import stat
from pathlib import Path
from urllib.parse import urlsplit

KEYS = {'sso_session', 'sso_start_url', 'sso_region', 'sso_registration_scopes',
        'sso_account_id', 'sso_role_name', 'region', 'output'}


def validate_sso(settings):
    if (not isinstance(settings, dict) or set(settings) != {'start_url', 'region', 'session'}
            or any(not isinstance(v, str) or not v or '\n' in v or '\r' in v for v in settings.values())):
        raise ValueError('aws_sso requires start_url, region and session strings')
    url = urlsplit(settings['start_url'])
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query:
        raise ValueError('aws_sso.start_url must be an HTTPS SSO portal URL')


def matches_portal(value, settings):
    url, expected = urlsplit(value), urlsplit(settings['start_url'])
    return (url.scheme, url.netloc, url.path.rstrip('/')) == (expected.scheme, expected.netloc, expected.path.rstrip('/'))


def configure_aws(root, home, agents, settings, *, preserve_sessions=False):
    write_aws(root, agents, render_aws(home, settings, preserve_sessions=preserve_sessions))


def render_aws(home, settings, *, preserve_sessions=False):
    validate_sso(settings)
    path = Path(os.environ.get('AWS_CONFIG_FILE') or home / '.aws/config').expanduser()
    source = configparser.RawConfigParser()
    try:
        # A FIFO must not hold the installer lock while waiting for a writer.
        with open(path, opener=lambda name, flags: os.open(name, flags | os.O_NONBLOCK)) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError(f'AWS configuration must be a regular file: {path}')
            source.read_file(stream)
    except FileNotFoundError:
        if path.is_symlink():
            raise
    except configparser.Error as error:
        raise ValueError(f"Cannot read {path}: {error}") from error
    result = configparser.RawConfigParser()
    sessions = set()
    for section in source.sections():
        if section.startswith('sso-session ') and matches_portal(source.get(section, 'sso_start_url', fallback=''), settings):
            sessions.add(section[len('sso-session '):])
            result[section] = {k:v for k,v in source.items(section) if k in KEYS}
    for section in source.sections():
        if section == 'default' or section.startswith('profile '):
            if source.get(section, 'sso_session', fallback='') in sessions or matches_portal(source.get(section, 'sso_start_url', fallback=''), settings):
                result[section] = {k:v for k,v in source.items(section) if k in KEYS}
                if not preserve_sessions and source.get(section, 'sso_session', fallback='') in sessions:
                    result[section]['sso_session'] = settings['session']
    configured_session = 'sso-session ' + settings['session']
    if sessions and not result.has_section(configured_session):
        # Keep the preset's login alias available, but preserve imported profile
        # session names: AWS keys the copied token cache by that exact name.
        first_session = next(s for s in result.sections() if s.startswith('sso-session '))
        result[configured_session] = dict(result[first_session])
    if not sessions:
        result['sso-session ' + settings['session']] = {'sso_start_url':settings['start_url'],
                                     'sso_region':settings['region'],
                                     'sso_registration_scopes':'sso:account:access'}
    output = io.StringIO()
    result.write(output)
    return output.getvalue()


def write_aws(root, agents, content):
    for agent in agents:
        target = root / 'tools' / agent / 'jeap-aws-config'
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        target.chmod(0o600)
