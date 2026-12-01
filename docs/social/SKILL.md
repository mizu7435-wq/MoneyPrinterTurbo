---
name: social-accounts
description: Use when the user wants to check likes, comments, views or performance of their Instagram or TikTok posts or video series, rank episodes, reply to or moderate Instagram comments, or post a generated video to Instagram or TikTok, using MoneyPrinterTurbo's social integration.
---

# Instagram and TikTok accounts

Run every command from the MoneyPrinterTurbo root as
`uv run python -m app.services.social <command>`. Output is JSON (except
`report --markdown`). Setup steps for the person are in `docs/social/README.md`.

## Start

1. `status` shows which accounts are connected. If neither is, point the person
   to `docs/social/README.md`; do not ask for passwords, only OAuth works.
2. `sync` before any analysis. It stores a new snapshot of every recent post.

## Read

* `report --series "<name>" --markdown` ranks episodes (0-100, 50 = series
  average). Use JSON output when you need per-signal detail (`signal_z`).
  Episodes marked "(early)" are younger than the measurement age; say so.
* `comments --series "<name>"` lists stored Instagram comments.
  `comments --platform instagram --post <id> --live` reads them fresh.
* `account instagram|tiktok` shows follower counts.
* TikTok gives counts only. Never claim to have read TikTok comment text.

## Act

These change the person's public accounts. Do them only when the person asked
for that specific action, and show them the exact caption or reply text first
unless they already approved it.

* `post --platform instagram|tiktok|both --video <mp4> --caption "<text>" --series "<name>" --episode <n>`
  TikTok defaults to `--tiktok-mode draft` (lands in their TikTok inbox).
  Use `--tiktok-mode direct` only when asked; unaudited apps post privately.
* `reply --comment <id> --message "<text>"`
* `hide --comment <id>` (`--unhide` to undo)
* `delete-comment --comment <id> --yes` is permanent: confirm with the person first.

## Organise

* `series-rule --name "<series>" --keywords "#tag" "phrase"` auto-assigns posts by caption.
* `tag --platform <p> --post <id> --series "<series>" --episode <n>` fixes one post.
* `weights --set engagement=0.4 ...` changes the scoring algorithm; `--reset` restores defaults.

Never print tokens or the contents of `storage/social/config.json`.
