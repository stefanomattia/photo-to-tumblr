#!/usr/bin/env python3
"""Preview or edit exact tags on original Tumblr queued posts, skipping reblogs."""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv
from requests_oauthlib import OAuth1Session

BASE = Path(__file__).resolve().parent
KEYS = ('TUMBLR_CONSUMER_KEY', 'TUMBLR_CONSUMER_SECRET',
        'TUMBLR_OAUTH_TOKEN', 'TUMBLR_OAUTH_TOKEN_SECRET')
API = 'https://api.tumblr.com/v2/blog/'


def norm(tag):
    return tag.strip().lstrip('#').casefold()


def request(session, method, url, **kwargs):
    response = session.request(method, url, timeout=40, **kwargs)
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError('{} returned HTTP {} (not JSON)'.format(method, response.status_code))
    status = payload.get('meta', {}).get('status', response.status_code)
    if response.status_code >= 400 or status >= 400 or payload.get('errors'):
        raise RuntimeError('{} HTTP {}: {}'.format(method, status, str(payload.get('errors') or payload.get('meta'))[:500]))
    return payload.get('response', {})


def queue_snapshot(session, root):
    posts, seen = [], set()
    offset = 0
    while True:
        response = request(session, 'GET', root + '/posts/queue', params={'offset': offset, 'limit': 20})
        batch = response.get('posts')
        if not isinstance(batch, list):
            raise RuntimeError('Unexpected queue response at offset {}'.format(offset))
        for post in batch:
            pid = str(post.get('id_string') or post.get('id') or '')
            if not pid or pid in seen:
                raise RuntimeError('Duplicate/missing post ID during pagination; queue may have changed')
            seen.add(pid)
            posts.append(post)
        print('[Queue] Retrieved {} posts'.format(len(posts)), flush=True)
        if len(batch) < 20:
            break
        offset += 20
        if offset > 10000:
            raise RuntimeError('Queue unexpectedly large; stopping')
    return posts


def proposed(tags, removals, additions):
    result = [t for t in tags if norm(t) not in removals]
    seen = {norm(t) for t in result}
    for tag in additions:
        if norm(tag) not in seen:
            result.append(tag)
            seen.add(norm(tag))
    return result


def full_post(session, root, pid):
    return request(session, 'GET', root + '/posts/' + quote(pid), params={'post_format': 'npf'})


def is_reblog(post):
    # Check the individual post, not the abbreviated queue entry.
    return any(post.get(key) for key in (
        'parent_post_id', 'reblogged_from_id', 'reblogged_from_id_string',
        'reblogged_from_url', 'reblogged_root_id', 'reblogged_root_id_string'
    ))

def npf_payload(post, tags, allow_reblogs):
    content = post.get('content')
    layout = post.get('layout', [])
    if not isinstance(content, list) or not isinstance(layout, list):
        raise RuntimeError('NPF post lacks valid content/layout; cannot safely edit')
    if post.get('queued_state') == 'scheduled' and not post.get('publish_on'):
        raise RuntimeError('Scheduled NPF post has no publish_on value')
    data = {'content': content, 'layout': layout, 'tags': ','.join(tags), 'state': 'queue'}
    if post.get('queued_state') == 'scheduled':
        data['publish_on'] = post['publish_on']
    if post.get('source_url'):
        data['source_url'] = post['source_url']
    if post.get('interactability_reblog'):
        data['interactability_reblog'] = post['interactability_reblog']
    if post.get('parent_post_id'):
        if not allow_reblogs:
            raise RuntimeError('NPF reblog requires --allow-npf-reblogs (test one post first)')
        for key in ('parent_post_id', 'parent_tumblelog_uuid', 'reblog_key'):
            if not post.get(key):
                raise RuntimeError('NPF reblog missing ' + key)
            data[key] = post[key]
        # Do not pass trail or exclusion parameters: these could rewrite the trail.
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--remove', nargs='+', default=[], metavar='TAG')
    parser.add_argument('--add', nargs='+', default=[], metavar='TAG')
    parser.add_argument('--only-if-tag', metavar='TAG')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--limit', type=int, help='Maximum number of matching posts to modify')
    args = parser.parse_args()
    if not (args.remove or args.add):
        parser.error('Provide --remove and/or --add')
    if args.limit is not None and args.limit < 1:
        parser.error('--limit must be at least 1')
    remove = {norm(t) for t in args.remove if norm(t)}
    add = [t.strip().lstrip('#') for t in args.add if norm(t)]
    if not (remove or add):
        parser.error('No valid tags supplied')

    load_dotenv(BASE / '.env')
    blog = os.getenv('TUMBLR_BLOG', '').strip().lower()
    if not blog:
        parser.error('TUMBLR_BLOG missing in .env')
    if '.' not in blog:
        blog += '.tumblr.com'
    missing = [k for k in KEYS if not os.getenv(k)]
    if missing:
        parser.error('Missing credentials: ' + ', '.join(missing))
    session = OAuth1Session(os.environ[KEYS[0]], client_secret=os.environ[KEYS[1]],
                            resource_owner_key=os.environ[KEYS[2]],
                            resource_owner_secret=os.environ[KEYS[3]])
    session.headers['User-Agent'] = 'photo-to-tumblr-queue-tags/1.1'
    root = API + quote(blog, safe='.')
    print('Blog: {} | Mode: {}'.format(blog, 'APPLY' if args.apply else 'PREVIEW'))
    posts = queue_snapshot(session, root)
    changes = []
    skipped_reblogs = 0
    # Read each post individually before selection, including in preview mode.
    # Keep the full originals for NPF preflight, avoiding a second fetch.
    originals = {}
    for index, post in enumerate(posts, 1):
        pid = str(post.get('id_string') or post.get('id') or '')
        print('[Inspect {}/{}] {}...'.format(index, len(posts), pid), flush=True)
        detailed = full_post(session, root, pid)
        detailed_id = str(detailed.get('id_string') or detailed.get('id') or '')
        if detailed_id != pid:
            raise RuntimeError('Post ID mismatch during inspection: ' + pid)
        if detailed.get('state') not in ('queued', 'queue'):
            raise RuntimeError('Post is no longer queued: ' + pid)
        if is_reblog(detailed):
            skipped_reblogs += 1
            continue
        originals[pid] = detailed
        if post.get('state') not in ('queued', 'queue'):
            raise RuntimeError('Unexpected nonqueued post in queue response')
        before = detailed.get('tags')
        if not isinstance(before, list) or any(not isinstance(t, str) for t in before):
            raise RuntimeError('Unexpected tags on post {}'.format(post.get('id')))
        if args.only_if_tag and norm(args.only_if_tag) not in {norm(t) for t in before}:
            continue
        after = proposed(before, remove, add)
        if before != after:
            changes.append({'id': str(post.get('id_string') or post['id']),
                            'type': post.get('type'), 'before': before, 'after': after})
            if args.limit and len(changes) >= args.limit:
                break
    print('Skipped {} reblogs. Found {} original posts needing changes.'.format(skipped_reblogs, len(changes)))
    for i, item in enumerate(changes, 1):
        print('[{}/{}] {} ({})'.format(i, len(changes), item['id'], item['type']))
        print(' BEFORE:', ', '.join(item['before']) or '(none)')
        print(' AFTER: ', ', '.join(item['after']) or '(none)')
    if not args.apply or not changes:
        print('Preview only: no changes made.' if not args.apply else 'Nothing to change.')
        return 0

    # Preflight every selected NPF post BEFORE making any changes. A full backup
    # contains the content/layout/trail returned by Tumblr for recovery.
    full = {}
    payloads = {}
    for i, item in enumerate(changes, 1):
        if item['type'] == 'text':
            print('[Preflight {}/{}] Reading NPF post {}...'.format(i, len(changes), item['id']), flush=True)
            post = originals[item['id']]
            if str(post.get('id')) != item['id']:
                raise RuntimeError('Post ID mismatch during preflight')
            if post.get('state') not in ('queued', 'queue'):
                raise RuntimeError('Post is no longer queued: ' + item['id'])
            if post.get('tags') != item['before']:
                raise RuntimeError('Tags changed since queue snapshot: ' + item['id'])
            if is_reblog(post):
                raise RuntimeError('STOP: reblog detected during NPF preflight: ' + item['id'])
            payloads[item['id']] = npf_payload(post, item['after'], False)
            full[item['id']] = post
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    backup = BASE / ('tumblr_queue_tags_backup_' + stamp + '.json')
    with backup.open('x', encoding='utf-8') as stream:
        json.dump({'blog': blog, 'queue_order': [str(p.get('id_string') or p['id']) for p in posts],
                   'changes': changes, 'npf_originals': full}, stream, indent=2, ensure_ascii=False)
    print('Backup:', backup, flush=True)

    for i, item in enumerate(changes, 1):
        pid = item['id']
        print('[Apply {}/{}] {}...'.format(i, len(changes), pid), flush=True)
        if pid in payloads:
            request(session, 'PUT', root + '/posts/' + quote(pid), json=payloads[pid])
            updated = full_post(session, root, pid)
            for field in ('content', 'layout', 'trail', 'queued_state', 'publish_on'):
                if updated.get(field) != full[pid].get(field):
                    raise RuntimeError('STOP: {} changed on post {}. Check backup {}'.format(field, pid, backup))
            if updated.get('tags') != item['after'] or updated.get('state') not in ('queued', 'queue'):
                raise RuntimeError('STOP: tag/state verification failed for {}'.format(pid))
        else:
            request(session, 'POST', root + '/post/edit', data={'id': pid, 'tags': ','.join(item['after'])})
            # Verify this post directly; check full queue order once after all edits.
            updated = full_post(session, root, pid)
            updated_id = str(updated.get('id_string') or updated.get('id') or '')
            if updated_id != pid or updated.get('tags') != item['after'] or updated.get('state') not in ('queued', 'queue'):
                raise RuntimeError('STOP: legacy tag/state verification failed for {}'.format(pid))
        print('  Verified.', flush=True)
    final_queue = queue_snapshot(session, root)
    original_ids = [str(p.get('id_string') or p['id']) for p in posts]
    final_ids = [str(p.get('id_string') or p['id']) for p in final_queue]
    if final_ids != original_ids:
        raise RuntimeError('STOP: queue order/membership changed. Inspect backup {}'.format(backup))
    print('Completed {} edits. Queue order verified. Backup: {}'.format(len(changes), backup))
    print('Review the media after the first one-post test.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print('ERROR:', exc, file=sys.stderr)
        sys.exit(1)
