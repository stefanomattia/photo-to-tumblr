# Photo to Tumblr

Command-line tools to preview, draft, or queue attributed photographs from Flickr and Instagram to a Tumblr blog. The destination and OAuth credentials are configured locally, not stored in the repository.

## Requirements

- Python 3.9+ and `pip` (use a supported Python release for your operating system)
- macOS or Linux with Playwright Chromium support
- A Tumblr account, blog, and registered [Tumblr API application](https://www.tumblr.com/oauth/apps)
- Permission to republish the selected photographs

## Installation

Clone the repository and install the required dependencies:

```sh
git clone https://github.com/stefanomattia/photo-to-tumblr.git
cd photo-to-tumblr
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Configure Tumblr with `setup.py`

Run the interactive setup:

```sh
python setup.py
```

The setup script asks for:

1. Your Tumblr blog hostname, for example `yourtumblr.tumblr.com`.
2. Tumblr OAuth consumer key.
3. Tumblr OAuth consumer secret.
4. Tumblr OAuth access token.
5. Tumblr OAuth access token secret.

#### Where to obtain the four Tumblr credentials

1. Sign in to [Tumblr Applications](https://www.tumblr.com/oauth/apps). Register an application if you do not already have one, then copy its **Consumer Key** and **Consumer Secret**.
2. Open the [Tumblr API Console](https://api.tumblr.com/console/auth). Enter the application's Consumer Key and Consumer Secret to access the console.
3. Authorise the application with the Tumblr account that owns the blog when prompted. In the authorised console, locate the **OAuth access token** and **OAuth token secret** for that session. These are the values used for `TUMBLR_OAUTH_TOKEN` and `TUMBLR_OAUTH_TOKEN_SECRET`, respectively. The console interface may vary; if it does not expose both values, follow Tumblr's [OAuth 1.0a authorization documentation](https://www.tumblr.com/docs/en/api/v2#oauth1-authorization) to generate an access-token pair.
4. Run `python setup.py` and enter the blog hostname and all four credentials when prompted. Never paste the credentials into an issue, README, commit, or screenshot.

The Consumer Key/Secret identify the application; the OAuth Token/Token Secret grant access to the authorised account. They are **not interchangeable**.

The setup script writes a private `.env` in the project directory. Its configuration keys are:

```dotenv
TUMBLR_BLOG=yourtumblr.tumblr.com
TUMBLR_CONSUMER_KEY=
TUMBLR_CONSUMER_SECRET=
TUMBLR_OAUTH_TOKEN=
TUMBLR_OAUTH_TOKEN_SECRET=
```

The values above are placeholders, **not usable credentials**. The uploaders require a real `TUMBLR_BLOG` value; they do not assume a personal default. The setup script asks before updating an existing `.env`, so existing credentials can be retained. Do not commit or share `.env`.

### Sign in to Flickr and Instagram

The source-site browser sessions are separate from Tumblr's OAuth credentials. Initialise each browser profile on every computer where you use the project:

```sh
python flickr_extractor.py --login
python instagram_extractor.py --login
```

Sign in within the Playwright Chromium window, complete any verification, then return to Terminal and press Enter to close the browser and save the session. Profiles are stored locally in `.flickr_browser_profile/` and `.instagram_browser_profile/`. Do not commit them. If a session expires, repeat the relevant `--login` command.

## Tag management

There are two complementary ways to manage tags: configure tags for **new Flickr and Instagram uploads** in `tags.toml`, or use `tumblr_queue_tags.py` to **bulk-edit tags on existing queued posts**. Changing `tags.toml` does not retroactively update posts already in Tumblr.

### Tags for new uploads (`tags.toml`)

Both uploaders automatically read tags from `tags.toml` in the project directory. The file has three sections: `[common]` for tags on every post, `[flickr]` for Flickr uploads, and `[instagram]` for Instagram uploads. Tags are applied to both Tumblr drafts and queued posts; preview mode shows the tags without posting.

Running `python setup.py` creates `tags.toml` from `tags.toml.example` if the file does not already exist. Existing tag settings are never overwritten. You can also initialize it manually:

```sh
cp tags.toml.example tags.toml
```

Edit `tags.toml` to suit your preferences:

```toml
[common]
tags = [
    "uploaded with photo-to-tumblr",
    "photography"
]

[flickr]
tags = ["flickr", "film photography"]

[instagram]
tags = ["instagram", "if you leave"]
```

- Each quoted entry is **one tag**, including phrases with spaces such as `"if you leave"`.
- The leading `#` is optional; the loader removes it automatically. You do not need to type hashtags in the configuration.
- Common and source-specific tags are combined in order; duplicates are removed case-insensitively and blank entries are ignored.
- `"uploaded with photo-to-tumblr"` is the provided default, but you can edit or remove it.
- If `tags.toml` is absent, the loader uses the default tag. If the file exists but contains invalid TOML or invalid tag lists, the upload stops with an error rather than posting with unintended tags.
- Keep your personal `tags.toml` out of Git; commit `tags.toml.example` so new installations have a template.

On Python 3.9 or 3.10, the loader needs `tomli`; add `tomli>=2.0; python_version < "3.11"` to `requirements.txt` if it is not already present. Python 3.11+ uses the standard-library `tomllib`.

### Bulk editing tags on queued posts (`tumblr_queue_tags.py`)

Use `tumblr_queue_tags.py` to add or remove exact tags across **existing original posts in the Tumblr queue**. It uses the same `TUMBLR_BLOG` and OAuth credentials from `.env` as the uploaders, but does not use `tags.toml`: specify the desired changes on the command line. Published posts and drafts are not targeted, and reblogs are skipped after individual post inspection (including NPF reblogs).

Run commands from the project directory with the virtual environment active. **Preview is the default**; nothing is edited unless you explicitly pass `--apply`.

```sh
# Preview adding a tag to original queued posts
python tumblr_queue_tags.py --add "impermanence"

# Apply the same change after reviewing the preview
python tumblr_queue_tags.py --add "impermanence" --apply

# Preview removing exact tags and adding replacements in one operation
python tumblr_queue_tags.py \
  --remove "if you leave" "uploaded with photo-to-tumblr" \
  --add "visual poetry" "melancholy"

# Limit a trial application to one matching original queued post
python tumblr_queue_tags.py --add "impermanence" --limit 1 --apply

# Only change original queued posts already carrying a specific tag
python tumblr_queue_tags.py --only-if-tag "photography" --add "visual poetry"
```

- `--add TAG [TAG ...]` appends missing tags; `--remove TAG [TAG ...]` removes specified tags. Both can be combined. Existing unrelated tags are preserved.
- Matching for removal, duplicate prevention and `--only-if-tag` is **exact and case-insensitive**, not substring matching. Multiword tags must be quoted; a leading `#` is optional.
- `--only-if-tag TAG` restricts edits to posts already carrying that tag. `--limit N` restricts the number of matching posts selected for editing, not the number inspected.
- Each run retrieves the queue and checks individual posts to exclude reblogs before selecting changes. The script prints the proposed before/after tags and the number of reblogs skipped.
- With `--apply`, the script performs preflight checks, writes a timestamped `tumblr_queue_tags_backup_*.json` file before editing, verifies each edit, and checks queue order at the end. **A backup is not an automatic rollback**: stop and inspect any error before retrying.
- For safety, test with `--limit 1 --apply` and inspect the resulting Tumblr post before running a large batch. Do not add an NPF-reblog override: the script intentionally leaves reblogs untouched.
- Keep generated backup JSON files private and out of Git; they may contain post content and metadata.

## Usage

Replace the **placeholder** photo IDs and shortcodes below with real URLs. The examples are intentionally not links to real photographs.

### Flickr

```sh
# Preview (no upload)
python flickr_to_tumblr.py "https://www.flickr.com/photos/EXAMPLE_USER/PHOTO_ID/"

# Save as a Tumblr draft
python flickr_to_tumblr.py "https://www.flickr.com/photos/EXAMPLE_USER/PHOTO_ID/" --draft

# Add to the Tumblr queue
python flickr_to_tumblr.py "https://www.flickr.com/photos/EXAMPLE_USER/PHOTO_ID/" --queue
```

The Flickr extractor reads the photographer, photo title when available, and image sizes. Captions link to the photographer's Flickr profile and the original photograph, with the title italicised when present. The uploader attempts explicitly available sizes, largest first.

When no explicit download is available, the displayed-image fallback may be used. Before a draft or queue upload via that fallback, the uploader asks whether you have permission from the photo owner to publish it on Tumblr. Only an explicit `Y` proceeds; `N` or an empty response cancels. Preview mode never uploads. Only republish photographs you are authorised to use.

### Instagram

```sh
# Preview (no upload)
python instagram_to_tumblr.py "https://www.instagram.com/p/EXAMPLE_SHORTCODE/"

# Draft the selected carousel item
python instagram_to_tumblr.py "https://www.instagram.com/p/EXAMPLE_SHORTCODE/?img_index=2" --draft

# Queue a post
python instagram_to_tumblr.py "https://www.instagram.com/p/EXAMPLE_SHORTCODE/" --queue
```

Quote complete URLs so shell characters such as `?` and `&` are not interpreted. `img_index=2` selects the second item of a carousel. The uploader rejects a mismatch rather than silently uploading the wrong item. Captions link to the Instagram profile and original post.

Both uploaders support `--show-browser` for troubleshooting. Use `--help` to see the installed version's options.

## Optional zsh shortcuts

Add these functions to `~/.zshrc` if the repository is installed at `~/src/photo-to-tumblr`:

```zsh
fq() {
  (cd "$HOME/src/photo-to-tumblr" && .venv/bin/python flickr_to_tumblr.py "$1" --queue)
}
ig() {
  (cd "$HOME/src/photo-to-tumblr" && .venv/bin/python instagram_to_tumblr.py "$1" --draft)
}
iq() {
  (cd "$HOME/src/photo-to-tumblr" && .venv/bin/python instagram_to_tumblr.py "$1" --queue)
}
```

Reload your shell configuration:

```sh
source ~/.zshrc
```

Then use, for example, `fq "FLICKR_PHOTO_URL"`, `ig "INSTAGRAM_POST_URL"`, or `iq "INSTAGRAM_POST_URL"`. The functions use the project's virtual-environment Python directly; activating `.venv` first is unnecessary.

## Troubleshooting

- **`ModuleNotFoundError: No module named 'bs4'`:** Run `.venv/bin/python -m pip install -r requirements.txt`.
- **Chromium not installed:** Run `.venv/bin/python -m playwright install chromium`.
- **Flickr or Instagram login not recognised:** Reopen the corresponding extractor with `--login` and verify the session in its Chromium profile. For Flickr, compare `--show-browser --debug` with `--debug` to distinguish headed/headless behaviour.
- **No Flickr image candidates:** The page may be inaccessible, require authentication, or have no discoverable image. Inspect the extractor's diagnostic output.
- **Flickr download timeout:** Try `--show-browser` to inspect the download action; an intermittent failure may succeed on retry. Check the Tumblr queue before retrying an upload to avoid duplicates.
- **Wrong Instagram carousel image:** Include `?img_index=N` in the quoted URL.
- **Tumblr authentication error:** Verify the four OAuth credentials and that the authorised account can post to `TUMBLR_BLOG`.

## Privacy and repository hygiene

Keep `.env`, `tags.toml`, `.venv/`, `.flickr_browser_profile/`, and `.instagram_browser_profile/` out of Git. Verify with `git status` and `git check-ignore -v .env`. Check public files for personal names, blog names, real photo URLs, and credentials before publishing. Removing them from the latest files does not erase older Git commit history.
