#!/usr/bin/env python3
"""Extract publicly exposed Flickr download sizes and attribution.

Persistent login: python3 flickr_extractor.py --login
Extract: python3 flickr_extractor.py URL [--show-browser] [--debug]
"""
import argparse
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

PROFILE = Path(__file__).resolve().parent / '.flickr_browser_profile'


def identity(url):
    parsed = urlparse(url)
    match = re.match(r'^/photos/([^/]+)/([0-9]+)', parsed.path)
    if parsed.hostname not in ('www.flickr.com', 'flickr.com') or not match:
        raise ValueError('Expected a Flickr photo URL')
    return match.group(2), f'https://www.flickr.com/photos/{match.group(1)}/{match.group(2)}/'


def photo_title(html):
    """Read the Flickr photo title, excluding generic site suffixes."""
    soup = BeautifulSoup(html, 'html.parser')
    tag = soup.select_one('meta[property="og:title"]')
    title = (tag.get('content', '') if tag else '').strip()
    if not title and soup.title:
        title = soup.title.get_text(' ', strip=True)
    title = re.sub(r'\s*[|]\s*Flickr\s*$', '', title, flags=re.I).strip()
    return title or None


def photographer_name(html):
    soup = BeautifulSoup(html, 'html.parser')
    for selector in ('meta[name="author"]', 'meta[property="article:author"]'):
        tag = soup.select_one(selector)
        if tag and tag.get('content'):
            return tag['content'].strip()
    tag = soup.select_one('meta[property="og:description"]')
    if tag:
        match = re.search(r'\bby\s+(.+?)(?:\s+on Flickr|[.!]|$)', tag.get('content', ''), re.I)
        if match:
            return match.group(1).strip()
    for selector in ('.attribution-info .owner-name', '.photo-name-line-1 a', '.owner-name'):
        tag = soup.select_one(selector)
        if tag and tag.get_text(strip=True):
            return tag.get_text(strip=True)
    return None


def menu_sizes(page, photo_id):
    anchors = page.locator('a[href]').evaluate_all('''nodes => nodes.map(a => ({
        text: (a.innerText || a.textContent || '').trim(), href: a.href
    }))''')
    found = {}
    for anchor in anchors:
        parsed = urlparse(anchor['href'])
        if parsed.hostname not in ('www.flickr.com', 'flickr.com') or parsed.path != '/photo_download.gne':
            continue
        query = parse_qs(parsed.query)
        if query.get('id') != [photo_id]:
            continue
        match = re.search(r'(\d+)\s*[×x]\s*(\d+)', anchor['text'])
        if not match:
            continue
        width, height = map(int, match.groups())
        found[anchor['href']] = {'label': anchor['text'], 'width': width, 'height': height,
                                 'size_code': query.get('size', [None])[0],
                                 'download_url': anchor['href']}
    return sorted(found.values(), key=lambda x: x['width'] * x['height'], reverse=True)


def displayed_images(page, photo_id):
    raw = page.locator('img').evaluate_all('''imgs => imgs.map(i => ({
        url: i.currentSrc || i.src, width: i.naturalWidth, height: i.naturalHeight
    }))''')
    soup = BeautifulSoup(page.content(), 'html.parser')
    for tag in soup.select('meta[property="og:image"], img[data-src]'):
        url = tag.get('content') or tag.get('data-src')
        if url:
            raw.append({'url': url, 'width': 0, 'height': 0})
    pattern = re.compile(rf'^/[0-9]+/{re.escape(photo_id)}_[0-9a-f]+(?:_[a-z0-9]+)?\.(?:jpe?g|png|webp)$', re.I)
    images = {}
    for item in raw:
        url = item.get('url') or ''
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname != 'live.staticflickr.com' or not pattern.fullmatch(parsed.path):
            continue
        width, height = int(item.get('width') or 0), int(item.get('height') or 0)
        if url not in images or width * height > images[url]['width'] * images[url]['height']:
            images[url] = {'label': 'Displayed image', 'width': width, 'height': height,
                           'size_code': None, 'download_url': url, 'source': 'display'}
    return sorted(images.values(), key=lambda x: x['width'] * x['height'], reverse=True)


def wait_for_download_control(page):
    """Wait for Flickr to render either enabled or disabled download control."""
    selector = '[title="Download this photo"], [title="You don’t have permission to download this photo"], [title="You don\'t have permission to download this photo"]'
    try:
        page.locator(selector).first.wait_for(state='attached', timeout=15000)
        return 'present'
    except PlaywrightTimeout:
        return 'timeout'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url', nargs='?')
    parser.add_argument('--login', action='store_true')
    parser.add_argument('--show-browser', action='store_true')
    parser.add_argument('--debug', action='store_true')
    args = parser.parse_args()
    if not args.login and not args.url:
        parser.error('Provide a Flickr URL or --login')
    try:
        PROFILE.mkdir(parents=True, exist_ok=True, mode=0o700)
        with sync_playwright() as playwright:
            context = playwright.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE), headless=not (args.login or args.show_browser),
                viewport={'width': 1440, 'height': 1000})
            try:
                page = context.pages[0] if context.pages else context.new_page()
                if args.login:
                    page.goto('https://www.flickr.com/', wait_until='domcontentloaded', timeout=45000)
                    print('Sign in to Flickr, then press Enter in Terminal to close Chromium.', file=sys.stderr)
                    input()
                    return 0
                photo_id, canonical = identity(args.url)
                print('[Flickr] Opening photo page...', file=sys.stderr, flush=True)
                page.goto(canonical, wait_until='domcontentloaded', timeout=45000)
                print('[Flickr] Waiting for download controls...', file=sys.stderr, flush=True)
                control_status = wait_for_download_control(page)
                # The control may be attached before Flickr populates its menu.
                sizes = menu_sizes(page, photo_id)
                if not sizes:
                    print('[Flickr] Checking download menu...', file=sys.stderr, flush=True)
                    for selector in ('[title="Download this photo"]',
                                     '[data-track="photo-page-download"]',
                                     'button[aria-label*="Download"]',
                                     'a[aria-label*="Download"]'):
                        try:
                            button = page.locator(selector).first
                            if button.count() and button.is_visible():
                                button.click(timeout=3000)
                                page.wait_for_timeout(800)
                                sizes = menu_sizes(page, photo_id)
                                if sizes:
                                    break
                        except Exception:
                            continue
                # A short bounded wait for menu entries, without relying on a fixed page-load delay.
                if not sizes and page.locator('[title="Download this photo"]').count():
                    try:
                        page.locator('a[href*="photo_download.gne"]').first.wait_for(state='attached', timeout=5000)
                        sizes = menu_sizes(page, photo_id)
                    except PlaywrightTimeout:
                        pass
                photographer = photographer_name(page.content())
                if args.debug:
                    print('PAGE URL:', page.url, file=sys.stderr)
                    print('PAGE TITLE:', page.title(), file=sys.stderr)
                    print('DOWNLOAD CONTROL:', control_status, file=sys.stderr)
                    print('BODY PREVIEW:', page.locator('body').inner_text(timeout=5000)[:1500], file=sys.stderr)
                    controls = page.locator('[title], [aria-label]').evaluate_all('''els => els.map(e => ({
                      tag:e.tagName, text:(e.innerText||'').trim().slice(0,80),
                      title:e.title||'', aria:e.getAttribute('aria-label')||''
                    })).filter(x => /download|photo/i.test(x.text+' '+x.title+' '+x.aria)).slice(0,30)''')
                    print('POSSIBLE CONTROLS:', json.dumps(controls, indent=2), file=sys.stderr)
                if not sizes:
                    print('[Flickr] Checking displayed-image fallback...', file=sys.stderr, flush=True)
                    sizes = displayed_images(page, photo_id)
                if args.debug:
                    print('Menu sizes:', json.dumps(sizes, indent=2, ensure_ascii=False), file=sys.stderr)
                print('[Flickr] Extraction complete: {} image candidates.'.format(len(sizes)), file=sys.stderr, flush=True)
                warning = None
                if not sizes:
                    warning = 'No downloadable or displayed image found.'
                elif sizes[0].get('source') == 'display':
                    warning = 'Displayed-image fallback used; verify reposting permission.'
                print(json.dumps({'photo_id': photo_id, 'photo_page_url': canonical,
                                  'photographer': photographer,
                                  'title': photo_title(page.content()),
                                  'photographer_url': canonical.rsplit('/', 2)[0] + '/',
                                  'largest_available': sizes[0] if sizes else None,
                                  'available_sizes': sizes, 'warning': warning},
                                 indent=2, ensure_ascii=False))
                return 0 if sizes else 2
            finally:
                context.close()
    except Exception as exc:
        print('Error:', exc, file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
