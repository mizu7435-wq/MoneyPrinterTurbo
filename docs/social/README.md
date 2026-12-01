# Instagram and TikTok: read engagement, score episodes, post videos

`app/services/social` connects MoneyPrinterTurbo (and an AI agent such as
Claude) to **your own** Instagram and TikTok accounts through the official
APIs. It can:

* pull every post's views, likes, comments, shares and saves into a local
  history (`storage/social/engagement.db`)
* read, reply to, hide and delete Instagram comments
* publish videos as Instagram Reels and to TikTok (as a draft or a direct post)
* rank the episodes of a series with a scoring algorithm whose weights you set

It never scrapes and never asks for your password. Access is granted with
OAuth on each platform's own sign-in page, and you can revoke it there at any
time.

## What each platform allows

| | Instagram | TikTok |
|---|---|---|
| Views, likes, comments, shares counts | Yes | Yes |
| Saves, reach, average watch time | Yes (Reels) | No |
| Read comment text | Yes | **No** (TikTok only exposes comment text to approved researchers) |
| Reply / hide / delete comments | Yes | No |
| Post a video | Yes, as a Reel | Yes: draft to your inbox, or direct post |
| Before app review | Works for your own account (you are an app tester) | Drafts work; direct posts are forced to private until TikTok audits the app |

## One-time setup you have to do

### 1. Instagram (about 20 minutes)

1. Switch your Instagram account to a **Professional** account (Creator or
   Business): Instagram app > Settings > Account type and tools.
2. Go to <https://developers.facebook.com/apps>, create an app, choose the
   **Other** use case and app type **Business**.
3. Add the **Instagram** product and pick **API setup with Instagram login**.
4. Under *Set up Instagram business login*, add a redirect URL. If you have no
   website, `https://localhost/` works: after approving you will land on a page
   that fails to load, and you only need to copy its address.
5. Under *App roles > Roles*, add your Instagram account as an **Instagram
   Tester**, then accept the invite in Instagram (Settings > Website
   permissions > Apps and websites > Tester invites).
6. Copy the **Instagram app ID** and **Instagram app secret** from the same
   page.

You do not need Meta's app review as long as only your own (tester) account
uses the app.

### 2. TikTok (about 20 minutes, plus the audit wait if you want public direct posts)

1. Go to <https://developers.tiktok.com/>, sign in, and create an app.
2. Add the products **Login Kit**, **Content Posting API** (turn on *Direct
   Post* if you want it) and make sure these scopes are enabled:
   `user.info.basic`, `user.info.profile`, `user.info.stats`, `video.list`,
   `video.upload`, `video.publish`.
3. Add a redirect URI under Login Kit (it must be `https://`), and verify the
   domain or URL prefix TikTok asks for.
4. Add your TikTok account as a **target user / sandbox user** so it can sign
   in before the app is approved.
5. Copy the **Client key** and **Client secret**.
6. Optional: submit the app for review. Until it passes, use draft mode
   (`--tiktok-mode draft`), or direct posts land as private videos.

### 3. Connect the accounts

From the MoneyPrinterTurbo folder:

```bash
uv run python -m app.services.social setup instagram --app-id 123 --redirect-uri https://localhost/
# the secret is prompted for, so it does not end up in your shell history
uv run python -m app.services.social auth instagram
# open the printed URL, approve, then paste the address you landed on:
uv run python -m app.services.social auth instagram --redirect-url "https://localhost/?code=..."

uv run python -m app.services.social setup tiktok --client-key abc --redirect-uri https://your.site/callback
uv run python -m app.services.social auth tiktok
uv run python -m app.services.social auth tiktok --redirect-url "https://your.site/callback?code=..."

uv run python -m app.services.social status
```

Tokens are saved in `storage/social/config.json` (owner-only, and `storage/`
is gitignored). Instagram tokens last 60 days and are refreshed automatically
on each sync; TikTok access tokens last 24 hours and are refreshed with the
365-day refresh token.

### Giving a cloud agent access

A cloud session starts from a fresh copy of the repository, so it has no
`storage/` folder. Put the tokens in the environment's secret variables
instead (never in the repository):

```
SOCIAL_IG_ACCESS_TOKEN     SOCIAL_IG_USER_ID
SOCIAL_TIKTOK_CLIENT_KEY   SOCIAL_TIKTOK_CLIENT_SECRET   SOCIAL_TIKTOK_REFRESH_TOKEN
```

Copy the values from your local `storage/social/config.json` after running
`auth`. The Instagram token must be replaced every 60 days; the TikTok
refresh token lasts a year.

## Everyday use

```bash
# pull fresh numbers (run it daily so episodes are compared at the same age)
uv run python -m app.services.social sync

# tell it which posts belong to a series: by caption keyword...
uv run python -m app.services.social series-rule --name "Lost Key" --keywords "#lostkey" "lost key"
# ...or one post at a time
uv run python -m app.services.social tag --platform tiktok --post 7301... --series "Lost Key" --episode 3

# rank the episodes
uv run python -m app.services.social report --series "Lost Key" --markdown

# comments
uv run python -m app.services.social comments --series "Lost Key"
uv run python -m app.services.social reply --comment 1789... --message "Part 4 drops Friday!"

# post an episode everywhere (TikTok goes to drafts by default)
uv run python -m app.services.social post --platform both --video storage/tasks/<id>/final-1.mp4 \
    --caption "Lost Key ep 4 #lostkey" --series "Lost Key" --episode 4
```

Episode numbers are detected automatically from captions such as "Ep 4",
"Part 4" or "Episode #4".

## The scoring algorithm

Each episode is measured at the same age (48 hours after posting by default,
`--age-hours` changes it) on five signals:

| Signal | What it is | Default weight |
|---|---|---|
| reach | views, log-scaled so one viral hit does not swamp everything | 0.25 |
| velocity | views per hour up to the measurement age | 0.20 |
| engagement | (likes + 2×comments + 3×shares + 3×saves) / views | 0.30 |
| watch | average watch time / video length (Instagram Reels) | 0.15 |
| conversation | comments / views | 0.10 |

Each signal is compared with the other episodes of the same series on the same
platform (a z-score), the weighted signals are combined, and the result is
mapped to 0–100 where **50 is the series average**. An episode posted on both
platforms gets the average of its two scores. The report also compares your
top third of episodes with the bottom third (length, caption length, hashtag
count, posting hour) and summarises Instagram comments (positive and negative
share, questions, people asking for the next part, most common words).

Make it yours by changing the weights:

```bash
uv run python -m app.services.social weights --set engagement=0.4 watch=0.3 reach=0.1
uv run python -m app.services.social weights --reset
```

The logic lives in `app/services/social/scoring.py` if you want to add your own
signals.
