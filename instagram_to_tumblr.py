#!/usr/bin/env python3
"""Preview, draft or queue an Instagram photo to the configured Tumblr blog.

Requires instagram_extractor.py, .env and an Instagram Playwright login profile
in this directory. Default is preview only. Use --queue or --draft to upload.
Only repost photographs you have permission to use.
"""
import argparse
import html
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlparse, parse_qs
from PIL import Image
import pytumblr
from dotenv import load_dotenv
from tags import load_tags
from playwright.sync_api import sync_playwright

BASE = Path(__file__).resolve().parent
PROFILE = BASE / '.instagram_browser_profile'
MAX_BYTES = 30 * 1024 * 1024


def extract(url):
    print('[1/4] Extracting Instagram post...', flush=True)
    result = subprocess.run([sys.executable, str(BASE / 'instagram_extractor.py'), url],
                            stdout=subprocess.PIPE, text=True, timeout=150)
    if result.returncode:
        raise RuntimeError('Instagram extraction failed; see the specific error above')
    data = json.loads(result.stdout)
    print('[1/4] Extraction complete.', flush=True)
    requested = url.replace('\\?', '?').replace('\\=', '=')
    requested_index = parse_qs(urlparse(requested).query).get('img_index', ['1'])[0]
    if not requested_index.isdecimal() or int(requested_index) != data.get('img_index', 1):
        raise RuntimeError('Carousel index mismatch; refusing to upload the wrong photograph')
    if not data.get('image_candidates'):
        raise RuntimeError('No Instagram image candidates were identified')
    return data


def report_url(photo):
    url = (photo.get('largest_available') or {}).get('url')
    if not url:
        print('No direct image URL available.')
        return
    print('Direct image URL:', url)
    if sys.platform == 'darwin':
        try:
            subprocess.run(['pbcopy'], input=url, text=True, check=True, timeout=5)
            print('URL copied to macOS clipboard.')
        except (OSError, subprocess.SubprocessError) as exc:
            print('Clipboard unavailable:', exc, file=sys.stderr)


def download_candidates(photo, show_browser=False):
    """Fetch image through the authenticated Chromium context, largest first."""
    if not PROFILE.is_dir():
        raise RuntimeError('Missing Instagram profile. Run python3 instagram_extractor.py --login')
    print('[2/4] Starting authenticated Chromium...', flush=True)
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(PROFILE), headless=not show_browser, viewport={'width': 1440, 'height': 1000})
        try:
            page = context.pages[0] if context.pages else context.new_page()
            print('[2/4] Loading Instagram post...', flush=True)
            page.goto(photo['post_url'], wait_until='domcontentloaded', timeout=60000)
            print('[3/4] Downloading and validating image...', flush=True)
            for index, item in enumerate(photo['image_candidates'], 1):
                url = item.get('url', '')
                parsed = urlparse(url)
                if parsed.scheme != 'https' or not (parsed.hostname or '').endswith(('.cdninstagram.com', '.fbcdn.net')):
                    continue
                print('Trying image {}: {} x {}'.format(index, item.get('width'), item.get('height')), flush=True)
                try:
                    response = context.request.get(url, headers={'Referer': photo['post_url']}, timeout=30000)
                    if not response.ok:
                        print('  HTTP', response.status)
                        continue
                    content = response.body()
                    if not 100 < len(content) <= MAX_BYTES:
                        print('  Invalid image size:', len(content))
                        continue
                    with Image.open(io.BytesIO(content)) as image:
                        image.verify()
                    with Image.open(io.BytesIO(content)) as image:
                        actual = image.size
                        fmt = image.format
                    if fmt not in ('JPEG', 'PNG', 'WEBP'):
                        print('  Unsupported format:', fmt)
                        continue
                    if actual[0] < 300 or actual[1] < 300:
                        print('  Image too small:', actual)
                        continue
                    print('Downloaded:', len(content), 'bytes,', actual[0], 'x', actual[1], fmt)
                    return content, actual, fmt
                except Exception as exc:
                    print('  Download failed:', str(exc)[:200])
            return None, None, None
        finally:
            context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('url')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--queue', action='store_true')
    modes.add_argument('--draft', action='store_true')
    parser.add_argument('--show-browser', action='store_true')
    args = parser.parse_args()
    try:
        load_dotenv(BASE / '.env')
        tags = load_tags('instagram')
        print('Tumblr tags:', ', '.join(tags) if tags else '(none)')
        blog = os.getenv("TUMBLR_BLOG", "").strip().lower()
        if not blog:
            raise RuntimeError("TUMBLR_BLOG is required in .env")
        if not blog.endswith('.tumblr.com'):
            blog += '.tumblr.com'
        photo = extract(args.url)
        username = photo.get('photographer')
        print('Blog:', blog)
        print('Post:', photo['post_url'])
        print('Photographer:', username or '(unknown)')
        candidate = photo['image_candidates'][0]
        print('Best advertised resolution:', candidate.get('width'), 'x', candidate.get('height'))
        if not (args.queue or args.draft):
            print('PREVIEW ONLY: no image downloaded or Tumblr post created.')
            return 0
        if not username:
            raise RuntimeError('Photographer username unavailable; no Tumblr post created')
        state = 'queue' if args.queue else 'draft'
        load_dotenv(BASE / '.env')
        keys = ('TUMBLR_CONSUMER_KEY', 'TUMBLR_CONSUMER_SECRET',
                'TUMBLR_OAUTH_TOKEN', 'TUMBLR_OAUTH_TOKEN_SECRET')
        missing = [key for key in keys if not os.getenv(key)]
        if missing:
            raise RuntimeError('Missing Tumblr credentials: ' + ', '.join(missing))
        content, actual, fmt = download_candidates(photo, args.show_browser)
        if content is None:
            print('No image downloaded. No Tumblr post created.')
            report_url(photo)
            return 2
        profile_name = username.lstrip('@')
        profile_url = 'https://www.instagram.com/{}/'.format(profile_name)
        caption = 'by <a href="{}">{}</a> on <a href="{}">Instagram</a>'.format(
            html.escape(profile_url, quote=True),
            html.escape(username),
            html.escape(photo['post_url'], quote=True))
        client = pytumblr.TumblrRestClient(*(os.environ[key] for key in keys))
        with tempfile.TemporaryDirectory(prefix='instagram_tumblr_') as directory:
            extension = {'JPEG': 'jpg', 'PNG': 'png', 'WEBP': 'webp'}[fmt]
            image_path = Path(directory) / ('instagram.' + extension)
            image_path.write_bytes(content)
            print('[4/4] Uploading to Tumblr ({})...'.format(state), flush=True)
            result = client.create_photo(blog, state=state, format='html',
                                         caption=caption, tags=tags, link=photo['post_url'], data=str(image_path))
        print('Tumblr response:', json.dumps(result, indent=2, ensure_ascii=False))
        if not isinstance(result, dict) or not result.get('id'):
            raise RuntimeError('Tumblr returned no post ID; inspect account before retrying')
        print('{} created. Post ID: {}'.format(state.capitalize(), result['id']))
        print('Uploaded resolution: {} x {}'.format(*actual))
        return 0
    except Exception as exc:
        print('Error:', exc, file=sys.stderr)
        return 1

if __name__ == '__main__':
    sys.exit(main())
