#!/usr/bin/env python3
"""Preview, draft, or queue a Flickr photograph on the configured Tumblr blog.

Requires the existing flickr_extractor.py and .env in this directory.
Use --draft or --queue to upload. Default is preview-only.
Only explicitly advertised downloadable sizes are attempted, largest first.
"""
import argparse
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import pytumblr
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
from dotenv import load_dotenv
from tags import load_tags

BASE = Path(__file__).resolve().parent
# Destination is read from TUMBLR_BLOG in .env
MAX_BYTES = 30 * 1024 * 1024


def extract(url):
    print('[1/4] Extracting Flickr photo...', flush=True)
    run = subprocess.run([sys.executable, str(BASE / 'flickr_extractor.py'), url],
                         stdout=subprocess.PIPE, text=True, timeout=120)
    if run.returncode:
        raise RuntimeError('Flickr extraction failed; see messages above')
    result = json.loads(run.stdout)
    print('[1/4] Extraction complete.', flush=True)
    if not result.get('photographer') or not result.get('largest_available'):
        raise RuntimeError('Flickr returned no photographer or image sizes')
    return result


def advertised_sizes(result):
    """Accept only actual Flickr download-menu entries, sorted by area."""
    photo_id = str(result['photo_id'])
    candidates = []
    seen = set()
    for size in result.get('available_sizes', []):
        url = size.get('download_url', '')
        p = urlparse(url)
        q = parse_qs(p.query)
        if (p.scheme != 'https' or p.hostname not in ('www.flickr.com', 'flickr.com')
                or p.path != '/photo_download.gne' or q.get('id') != [photo_id]
                or not q.get('secret') or not q.get('size')):
            continue
        if url in seen:
            continue
        seen.add(url)
        candidates.append(size)
    candidates.sort(key=lambda x: int(x.get('width') or 0) * int(x.get('height') or 0), reverse=True)
    return candidates


def download_one(page, size, destination, photo_id, debug=False):
    """Click an advertised download link and capture Chromium's download event.

    Returns False only if the clicked endpoint explicitly responds HTTP 404.
    """
    url = size['download_url']
    statuses = []

    def observe(response):
        if response.url.startswith('https://www.flickr.com/photo_download.gne'):
            statuses.append(response.status)
            if debug:
                print('DIAGNOSTIC: download endpoint HTTP', response.status, flush=True)

    page.on('response', observe)
    try:
        # Select by Flickr's photo ID and size code, not visible label text.
        # The label may occur on a parent anchor, and href may be relative.
        def matching_link():
            links = page.locator('a[href*="photo_download.gne"]')
            for index in range(links.count()):
                candidate = links.nth(index)
                absolute = candidate.evaluate('(a) => a.href')
                parsed = urlparse(absolute)
                query = parse_qs(parsed.query)
                if (parsed.hostname in ('www.flickr.com', 'flickr.com')
                        and parsed.path == '/photo_download.gne'
                        and query.get('id') == [str(photo_id)]
                        and query.get('size') == [str(size['size_code'])]
                        and query.get('secret') == parse_qs(urlparse(url).query).get('secret')):
                    return candidate
            return None

        link = matching_link()
        if link is None or not link.is_visible():
            control = page.locator('[title="Download this photo"]').first
            control.wait_for(state='visible', timeout=15000)
            control.click(timeout=5000)
            page.wait_for_timeout(600)
            link = matching_link()
        if link is None:
            raise RuntimeError('Expected Flickr download link was not found in the open menu')
        link.wait_for(state='visible', timeout=10000)
        if debug:
            print('DIAGNOSTIC: selected link:', link.evaluate('(a) => a.href'), flush=True)
            print('DIAGNOSTIC: link target:', link.get_attribute('target'), flush=True)
        try:
            with page.expect_download(timeout=30000) as download_info:
                link.click(timeout=10000)
            download = download_info.value
        except PlaywrightTimeout:
            if 404 in statuses:
                return False
            raise RuntimeError('Chromium did not start a download; endpoint statuses: ' + str(statuses))
        error = download.failure()
        if error:
            raise RuntimeError('Chromium download failed: ' + error)
        download.save_as(str(destination))
        count = destination.stat().st_size
        if count > MAX_BYTES:
            raise RuntimeError('Image exceeds 30 MiB limit')
        with destination.open('rb') as stream:
            sig = stream.read(12)
        if count < 100 or not (sig.startswith(b'\xff\xd8\xff') or
                              sig.startswith(b'\x89PNG\r\n\x1a\n') or
                              (sig.startswith(b'RIFF') and sig[8:12] == b'WEBP')):
            raise RuntimeError('Browser downloaded a file that is not a recognised image')
        return count
    finally:
        page.remove_listener('response', observe)


def displayed_candidates(result):
    """Only accept displayed Flickr images tied to the requested photo ID."""
    candidates = []
    seen = set()
    pattern = re.compile(r'^/[0-9]+/' + re.escape(str(result['photo_id'])) +
                         r'_[0-9a-f]+(?:_[a-z0-9]+)?\.(?:jpe?g|png|webp)$', re.I)
    for item in result.get('available_sizes', []):
        url = item.get('download_url', '')
        parsed = urlparse(url)
        if (item.get('source') == 'display' and parsed.scheme == 'https'
                and parsed.hostname == 'live.staticflickr.com'
                and pattern.fullmatch(parsed.path) and url not in seen):
            candidates.append(item)
            seen.add(url)
    return candidates


def permission_confirmed():
    if not sys.stdin.isatty():
        print('Permission confirmation requires an interactive terminal; no post created.')
        return False
    try:
        answer = input('Do you have permission from the photo owner to publish this photo on Tumblr? [Y/N] ').strip().lower()
    except (EOFError, KeyboardInterrupt):
        print('\nPermission not confirmed; no post created.')
        return False
    return answer == 'y'


def download_displayed(context, candidates, destination, referer):
    """Fetch a page-exposed image; fall back to urllib if Playwright fails."""
    for item in candidates:
        url = item['download_url']
        print('Trying displayed image:', url.split('?')[0], flush=True)
        content = None
        try:
            response = context.request.get(url, headers={'Referer': referer}, timeout=30000)
            if response.ok:
                content = response.body()
            else:
                print('  Playwright HTTP', response.status, flush=True)
        except Exception as exc:
            print('  Playwright image fetch failed:', str(exc)[:200], flush=True)

        if content is None:
            print('  Retrying with Python urllib...', flush=True)
            try:
                request = Request(url, headers={'Referer': referer, 'User-Agent': 'Mozilla/5.0'})
                with urlopen(request, timeout=30) as response:
                    content = response.read(MAX_BYTES + 1)
            except Exception as exc:
                print('  urllib image fetch failed:', str(exc)[:200], flush=True)
                continue

        if not 100 < len(content) <= MAX_BYTES:
            print('  Invalid image size:', len(content), flush=True)
            continue
        sig = content[:12]
        if not (sig.startswith(b'\xff\xd8\xff') or
                sig.startswith(b'\x89PNG\r\n\x1a\n') or
                (sig.startswith(b'RIFF') and sig[8:12] == b'WEBP')):
            print('  Response is not a recognised image.', flush=True)
            continue
        destination.write_bytes(content)
        return item, len(content)
    return None, None


def format_flickr_caption(photo):
    """Title by linked photographer on linked photo page; omit missing title."""
    page_url = html.escape(photo['photo_page_url'], quote=True)
    owner_url = photo.get('photographer_url')
    if not owner_url:
        # The canonical photo URL contains the actual Flickr owner path.
        owner_url = photo['photo_page_url'].rstrip('/').rsplit('/', 1)[0] + '/'
    owner_url = html.escape(owner_url, quote=True)
    photographer = html.escape(photo['photographer'])
    title = (photo.get('title') or '').strip()
    prefix = '<em>{}</em> by '.format(html.escape(title)) if title else ''
    return (prefix + '<a href="{}">{}</a> on '
            '<a href="{}">Flickr</a>').format(owner_url, photographer, page_url)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url')
    parser.add_argument('--show-browser', action='store_true', help='Show Chromium and print download diagnostics')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--draft', action='store_true')
    modes.add_argument('--queue', action='store_true')
    modes.add_argument('--upload', action='store_true', help='Legacy synonym for --draft')
    args = parser.parse_args()
    try:
        load_dotenv(BASE / '.env')
        tags = load_tags('flickr')
        print('Tumblr tags:', ', '.join(tags) if tags else '(none)')
        blog = os.getenv("TUMBLR_BLOG", "").strip().lower()
        if not blog:
            raise RuntimeError("TUMBLR_BLOG is required in .env")
        if not blog.endswith('.tumblr.com'):
            blog += '.tumblr.com'
        photo = extract(args.url)
        sizes = advertised_sizes(photo)
        fallback = displayed_candidates(photo) if not sizes else []
        state = 'queue' if args.queue else 'draft'
        caption = format_flickr_caption(photo)
        print('Blog:', blog)
        print('Photographer:', photo['photographer'])
        print('Photo:', photo['photo_page_url'])
        print('Target state:', state)
        print('Caption HTML:', caption)
        if sizes:
            print('Advertised sizes:', ', '.join(x.get('label', '?') for x in sizes))
        elif fallback:
            print('No explicit downloads available. Displayed-image fallback found:', fallback[0]['download_url'])
        else:
            raise RuntimeError('No downloadable or displayed image found; no post created')
        if not (args.draft or args.queue or args.upload):
            print('PREVIEW ONLY: no download or Tumblr upload performed')
            return 0
        if fallback and not permission_confirmed():
            print('Cancelled: no Tumblr post created.')
            return 0
        keys = ('TUMBLR_CONSUMER_KEY', 'TUMBLR_CONSUMER_SECRET',
                'TUMBLR_OAUTH_TOKEN', 'TUMBLR_OAUTH_TOKEN_SECRET')
        missing = [key for key in keys if not os.getenv(key)]
        if missing:
            raise RuntimeError('Missing credentials: ' + ', '.join(missing))
        client = pytumblr.TumblrRestClient(*(os.environ[key] for key in keys))
        with tempfile.TemporaryDirectory(prefix='flickr_tumblr_') as directory:
            path = Path(directory) / 'photo.jpg'
            chosen = None
            profile = BASE / '.flickr_browser_profile'
            if not profile.is_dir():
                raise RuntimeError('No Flickr browser profile. Run: python3 flickr_extractor.py --login')
            # Reuse the exact Playwright Chromium profile used by the extractor.
            # The extractor subprocess has already exited, releasing the profile lock.
            print('[2/4] Starting authenticated Chromium...', flush=True)
            with sync_playwright() as playwright:
                context = playwright.chromium.launch_persistent_context(
                    user_data_dir=str(profile), headless=not args.show_browser,
                    accept_downloads=True, viewport={'width': 1440, 'height': 1000})
                try:
                    page = context.pages[0] if context.pages else context.new_page()
                    if args.show_browser:
                        print('DIAGNOSTIC: headed Chromium enabled', flush=True)
                        context.on('page', lambda popup: print('DIAGNOSTIC: new tab opened:', urlparse(popup.url).hostname, flush=True))
                        page.on('pageerror', lambda error: print('DIAGNOSTIC: page JavaScript error:', str(error)[:300], flush=True))
                        page.on('download', lambda download: print('DIAGNOSTIC: download event:', download.suggested_filename, flush=True))
                    print('[2/4] Loading Flickr photo page...', flush=True)
                    page.goto(photo['photo_page_url'], wait_until='domcontentloaded', timeout=45000)
                    print('[3/4] Downloading image...', flush=True)
                    for size in sizes:
                        print('Trying:', size.get('label', 'unknown'), flush=True)
                        count = download_one(page, size, path, photo['photo_id'], debug=args.show_browser)
                        if count is False:
                            print('  HTTP 404; trying next advertised size', flush=True)
                            continue
                        chosen = size
                        print('Downloaded:', count, 'bytes at', chosen.get('label'), flush=True)
                        break
                    if not sizes and fallback:
                        chosen, count = download_displayed(context, fallback, path, photo['photo_page_url'])
                        if chosen:
                            print('Downloaded displayed image:', count, 'bytes', flush=True)
                finally:
                    context.close()
            if chosen is None:
                raise RuntimeError('No image could be downloaded; no Tumblr post created')
            print('[4/4] Uploading to Tumblr ({})...'.format(state), flush=True)
            result = client.create_photo(blog, state=state, format='html',
                                         caption=caption, tags=tags, link=photo['photo_page_url'], data=str(path))
            print('Tumblr response:', json.dumps(result, indent=2))
            if not isinstance(result, dict) or not result.get('id'):
                raise RuntimeError('Tumblr returned no post ID; inspect account before retrying')
            print(f'{state.capitalize()} created. Post ID: {result["id"]}')
            print('Uploaded resolution:', chosen.get('width'), 'x', chosen.get('height'))
        return 0
    except Exception as exc:
        print('Error:', exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
