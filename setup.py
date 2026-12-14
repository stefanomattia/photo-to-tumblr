#!/usr/bin/env python3
"""Interactively create or update local Tumblr configuration without printing secrets."""
import getpass
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEST = ROOT / '.env'
KEYS = ('TUMBLR_CONSUMER_KEY', 'TUMBLR_CONSUMER_SECRET',
        'TUMBLR_OAUTH_TOKEN', 'TUMBLR_OAUTH_TOKEN_SECRET')


def initialize_tags():
    """Create editable tags.toml once; never overwrite user changes."""
    source = ROOT / 'tags.toml.example'
    destination = ROOT / 'tags.toml'
    if destination.exists():
        print('Existing tags.toml preserved.')
        return
    if not source.is_file():
        raise SystemExit('Missing tags.toml.example; cannot initialize tags')
    try:
        with destination.open('x', encoding='utf-8') as stream:
            stream.write(source.read_text(encoding='utf-8'))
    except FileExistsError:
        print('Existing tags.toml preserved.')
    else:
        print('Created tags.toml; edit it to configure common and platform tags.')


def parse_env(text):
    values = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def main():
    initialize_tags()
    old = parse_env(DEST.read_text()) if DEST.exists() else {}
    if DEST.exists():
        print('Existing .env found. Press Enter to keep a value.')
        if input('Update existing configuration? [y/N] ').strip().lower() not in ('y', 'yes'):
            print('No changes made.')
            return
    blog = input('Tumblr blog [{}]: '.format(old.get('TUMBLR_BLOG') or 'yourtumblr.tumblr.com')).strip()
    blog = blog or old.get('TUMBLR_BLOG')
    if not blog:
        raise SystemExit('Tumblr blog is required')
    blog = blog.lower().rstrip('/')
    for prefix in ('https://', 'http://'):
        if blog.startswith(prefix):
            blog = blog[len(prefix):]
    if not blog.endswith('.tumblr.com'):
        blog += '.tumblr.com'
    if '/' in blog or any(ch.isspace() for ch in blog):
        raise SystemExit('Invalid Tumblr blog hostname')
    values = dict(old)
    values['TUMBLR_BLOG'] = blog
    for key in KEYS:
        label = key.replace('TUMBLR_', '').replace('_', ' ').title()
        value = getpass.getpass('{}{}: '.format(label, ' [keep existing]' if old.get(key) else ''))
        if value:
            if '\n' in value or '\r' in value:
                raise SystemExit('Credential contains a newline')
            values[key] = value
        elif not old.get(key):
            raise SystemExit('Missing {}; no file written'.format(key))
    # Preserve unrelated entries and write safely without exposing credentials.
    lines = ['# Private Tumblr configuration; do not commit to Git']
    for key in ('TUMBLR_BLOG',) + KEYS:
        lines.append('{}={}'.format(key, values.pop(key)))
    for key, value in values.items():
        if key.isidentifier() and '\n' not in value and '\r' not in value:
            lines.append('{}={}'.format(key, value))
    temp = ROOT / '.env.tmp'
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write('\n'.join(lines) + '\n')
        os.chmod(temp, 0o600)
        os.replace(temp, DEST)
    finally:
        temp.unlink(missing_ok=True)
    print('Saved private .env for {}'.format(blog))


if __name__ == '__main__':
    main()
