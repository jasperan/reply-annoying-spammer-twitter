# reply-annoying-spammer-twitter

Twitter bot that replies to one target user's mentions with a canned message after a random delay (single file `reply.py`).
Tests: `uv run python -m unittest discover -s tests`.
State is in memory only (the `since_id` cursor): after a restart, already-answered mentions are re-checked through live `search_tweets`.
That duplicate check is best-effort: the search window can miss earlier replies, so double replies are possible.
