#!/usr/bin/env python3
"""Extract image URLs exposed by an Instagram post page, without downloading.
Install: pip install playwright beautifulsoup4 && python3 -m playwright install chromium
Login: python3 instagram_extractor.py --login
Extract: python3 instagram_extractor.py 'https://www.instagram.com/p/SHORTCODE/'
"""
import argparse
import html
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

PROFILE = Path(__file__).resolve().parent / '.instagram_browser_profile'

def identity(url):
    # Accept URLs copied with shell-escaped query delimiters inside quotes.
    url = url.replace('\\?', '?').replace('\\=', '=')
    p = urlparse(url)
    if p.hostname in ('instagram.com', 'www.instagram.com') and re.match(r'^/reels?(/|$)', p.path):
        raise ValueError('Instagram Reels are not supported. Only static photo posts and photo carousels can be uploaded to Tumblr.')
    m = re.match(r'^/p/([A-Za-z0-9_-]+)/?', p.path)
    if p.hostname not in ('instagram.com', 'www.instagram.com') or not m:
        raise ValueError('Unsupported Instagram URL. Please provide a photo post or photo carousel URL (/p/SHORTCODE/).')
    query = parse_qs(p.query)
    if 'img_index' not in query and ('img_index' in p.query or 'img_index' in p.path):
        raise ValueError('Malformed img_index parameter; refusing to select the first photo')
    raw_index = query.get('img_index', ['1'])[0]
    if not raw_index.isdecimal() or not 1 <= int(raw_index) <= 50:
        raise ValueError('img_index must be an integer between 1 and 50')
    index = int(raw_index)
    base = 'https://www.instagram.com/p/{}/'.format(m.group(1))
    return m.group(1), base + ('?img_index=' + str(index) if index > 1 else ''), index

def embedded_username(soup, image_paths, shortcode):
    """Find post owner in structured JSON, excluding unrelated accounts."""
    filenames = {path.rsplit('/', 1)[-1] for path in image_paths}
    def owner(node):
        if not isinstance(node, dict):
            return None
        for key in ('owner', 'user', 'author'):
            obj = node.get(key)
            if isinstance(obj, dict):
                name = obj.get('username')
                if isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9._]{1,30}', name):
                    return name
        return None
    def related(node):
        if not isinstance(node, dict):
            return False
        if node.get('shortcode') == shortcode or node.get('code') == shortcode:
            return True
        for key in ('display_url', 'src', 'url', 'thumbnail_src'):
            url = node.get(key)
            if isinstance(url, str) and urlparse(url).path.rsplit('/', 1)[-1] in filenames:
                return True
        return False
    for script in soup.select('script[type="application/json"], script[type="application/ld+json"], script[data-sjs]'):
        text = script.string or script.get_text()
        if not text or len(text) > 8000000:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        def walk(node, inherited=None, depth=0):
            if depth > 30:
                return None
            if isinstance(node, dict):
                current = owner(node) or inherited
                if related(node) and current:
                    return current
                for child in node.values():
                    match = walk(child, current, depth + 1)
                    if match:
                        return match
            elif isinstance(node, list):
                for child in node[:500]:
                    match = walk(child, inherited, depth + 1)
                    if match:
                        return match
            return None
        match = walk(data)
        if match:
            return match
    return None

def carousel_filename(soup, shortcode, index):
    """Select an indexed carousel child from JSON belonging to this post."""
    if index == 1:
        return None
    def find_media(node, depth=0):
        if depth > 30:
            return None
        if isinstance(node, dict):
            if node.get('code') == shortcode or node.get('shortcode') == shortcode:
                children = node.get('carousel_media')
                if not isinstance(children, list):
                    sidecar = node.get('edge_sidecar_to_children')
                    if isinstance(sidecar, dict):
                        children = [edge.get('node', {}) for edge in sidecar.get('edges', [])]
                if isinstance(children, list):
                    return children
            for value in node.values():
                match = find_media(value, depth + 1)
                if match is not None:
                    return match
        elif isinstance(node, list):
            for value in node[:500]:
                match = find_media(value, depth + 1)
                if match is not None:
                    return match
        return None
    for script in soup.select('script[type="application/json"], script[data-sjs]'):
        text = script.string or script.get_text()
        if not text or len(text) > 8000000:
            continue
        try:
            children = find_media(json.loads(text))
        except ValueError:
            continue
        if children is None:
            continue
        if index > len(children):
            raise ValueError('img_index {} exceeds carousel length {}'.format(index, len(children)))
        child = children[index - 1]
        urls = []
        def gather(node, depth=0):
            if depth > 12:
                return
            if isinstance(node, dict):
                for key in ('display_url', 'src', 'url'):
                    value = node.get(key)
                    if isinstance(value, str) and re.search(r'\.(?:jpg|jpeg|png|webp)$', urlparse(value).path, re.I):
                        urls.append({'url': value, 'width': node.get('width', 0), 'height': node.get('height', 0)})
                for value in node.values():
                    gather(value, depth + 1)
            elif isinstance(node, list):
                for value in node[:100]:
                    gather(value, depth + 1)
        gather(child)
        if urls:
            return urls
        raise ValueError('Selected carousel item has no accessible photo URL')
    raise ValueError('Cannot reliably identify indexed carousel item in page JSON; no upload attempted')

def extract(page, shortcode, index=1):
    soup = BeautifulSoup(page.content(), 'html.parser')
    found = {}
    def add(url, width=0, height=0, source='unknown'):
        if not isinstance(url, str):
            return
        url = html.unescape(url).replace('\\u0026', '&')
        p = urlparse(url)
        if (p.scheme != 'https' or not re.search(r'(^|\.)(cdninstagram\.com|fbcdn\.net)$', p.hostname or '')
                or not re.search(r'\.(?:jpe?g|png|webp)$', p.path, re.I)):
            return
        try:
            width, height = int(width or 0), int(height or 0)
        except (ValueError, TypeError):
            width = height = 0
        if url not in found or width * height > found[url]['width'] * found[url]['height']:
            found[url] = dict(url=url, width=width, height=height, source=source)
    for tag in soup.select('meta[property="og:image"], meta[name="twitter:image"]'):
        add(tag.get('content'), source='metadata')
    for img in page.locator('article img').evaluate_all('els => els.map(i => ({url:i.currentSrc||i.src,width:i.naturalWidth,height:i.naturalHeight}))'):
        add(img['url'], img['width'], img['height'], 'post_dom')
    # Only promote JSON versions of images identified in the post DOM.
    post_paths = {urlparse(u).path for u, entry in found.items()
                  if entry['source'] in ('post_dom', 'metadata')}
    for script in soup.select('script[type="application/json"], script[type="application/ld+json"], script[data-sjs]'):
        text = script.string or script.get_text()
        if not text or len(text) > 8000000:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        def walk(value, depth=0):
            if depth > 25:
                return
            if isinstance(value, dict):
                candidate = value.get('display_url') or value.get('src') or value.get('url')
                # Match the image filename, allowing different CDN sizes/hosts.
                if isinstance(candidate, str) and any(
                    urlparse(candidate).path.rsplit('/', 1)[-1] == path.rsplit('/', 1)[-1]
                    for path in post_paths):
                    add(candidate, value.get('width'), value.get('height'), 'embedded_json')
                for child in value.values():
                    walk(child, depth + 1)
            elif isinstance(value, list):
                for child in value[:500]:
                    walk(child, depth + 1)
        walk(data)
    author = None
    # The post header is more reliable than generic page description.
    for link in soup.select('article header a[href], article a[href]'):
        href = urlparse(link.get('href', '')).path
        match = re.fullmatch(r'/([A-Za-z0-9._]+)/?', href)
        if match and match.group(1) not in ('p', 'reel', 'explore', 'accounts'):
            author = match.group(1)
            break
    for tag in soup.select('meta[property="og:description"], meta[name="description"]'):
        if author:
            break
        match = re.search(r'@([A-Za-z0-9._]+)', tag.get('content', ''))
        if match:
            author = match.group(1)
            break
    author = embedded_username(soup, post_paths, shortcode) or author
    # Never choose an arbitrary page-wide JSON asset as the post photo.
    selected = [x for x in found.values() if x['source'] in ('post_dom', 'embedded_json')]
    if not selected:
        selected = [x for x in found.values() if x['source'] == 'metadata']
    if index > 1:
        carousel_images = carousel_filename(soup, shortcode, index)
        # These URLs come directly from the requested carousel child, not from
        # the first image's metadata. Include all advertised resolutions.
        selected = []
        for entry in carousel_images:
            add(entry['url'], entry.get('width'), entry.get('height'), 'carousel_item')
            if entry['url'] in found:
                selected.append(found[entry['url']])
        if not selected:
            raise ValueError('Selected carousel item has no valid image URLs')
    images = sorted(selected, key=lambda x: x['width'] * x['height'], reverse=True)
    return author, images

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url', nargs='?')
    parser.add_argument('--login', action='store_true')
    parser.add_argument('--show-browser', action='store_true')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args()
    if not args.login and not args.url:
        parser.error('Provide a post URL or --login')
    try:
        if not args.login:
            identity(args.url)
        PROFILE.mkdir(parents=True, exist_ok=True, mode=0o700)
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(str(PROFILE), headless=not (args.login or args.show_browser), viewport={'width': 1440, 'height': 1000})
            try:
                page = context.pages[0] if context.pages else context.new_page()
                if args.login:
                    page.goto('https://www.instagram.com/', wait_until='domcontentloaded', timeout=60000)
                    print('Log in using Chromium, then press Enter here to close.', file=sys.stderr)
                    input()
                    return 0
                shortcode, url, index = identity(args.url)
                print('[Instagram] Opening post (image {})...'.format(index), file=sys.stderr, flush=True)
                page.goto(url, wait_until='domcontentloaded', timeout=60000)
                print('[Instagram] Page loaded; waiting for post content...', file=sys.stderr, flush=True)
                try:
                    page.locator('article img').first.wait_for(state='attached', timeout=12000)
                except Exception:
                    pass
                page.wait_for_timeout(1000)
                print('[Instagram] Inspecting page metadata and embedded JSON...', file=sys.stderr, flush=True)
                author, images = extract(page, shortcode, index)
                print('[Instagram] Found {} image candidates.'.format(len(images)), file=sys.stderr, flush=True)
                if args.debug:
                    print('Loaded page:', page.url, file=sys.stderr)
                print(json.dumps({'shortcode': shortcode, 'post_url': url, 'img_index': index, 'photographer': author,
                                  'largest_available': images[0] if images else None,
                                  'image_candidates': images,
                                  'warning': 'Verify image selection and reposting permission; candidates may include previews or unrelated images.' if images else 'No accessible image found.'}, indent=2, ensure_ascii=False))
                return 0 if images else 2
            finally:
                context.close()
    except Exception as exc:
        print('Error:', exc, file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
