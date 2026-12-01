"""Own-account Instagram and TikTok integration.

This package talks only to the official Instagram API (Instagram Login) and
the TikTok for Developers v2 APIs. It never scrapes and never uses passwords:
every call is made with an OAuth token that the account owner granted.

Entry points:

* ``python -m app.services.social --help`` - command-line interface meant to
  be driven by a person or by an AI agent (all output is JSON).
* :mod:`.instagram`, :mod:`.tiktok` - thin API clients.
* :mod:`.store` - local SQLite history of posts, metric snapshots and comments.
* :mod:`.scoring` - the episode-scoring "algorithm" with tunable weights.
"""
