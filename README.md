# TAIR RSS feeds → Bluesky

Posts new items from TAIR's Jobs, News and Events RSS feeds to Bluesky, checking every 5 minutes.
This replaces the three Pipedream workflows. Pipedream Workflows went offline on 2026-12-04.

| Feed | URL | Post text | Link label | Hashtag |
|---|---|---|---|---|
| jobs | https://www.arabidopsis.org/api/news/jobs/rss | description | Read more here | #PlantSciJobs |
| news | https://www.arabidopsis.org/api/news/breakingnews/rss | title | Read more here | #News |
| events | https://www.arabidopsis.org/api/news/events/rss | title | More details | #Events |

To change a feed, its wording or its hashtag, edit `feeds.json`.

## How it works

- A GitHub Action (`.github/workflows/post.yml`) runs `post_feeds.py` every 5 minutes. GitHub delays scheduled runs, so they really start about 10 minutes apart, and a new item usually appears on Bluesky within about 20 minutes.
- `state/posted.json` records which items have been posted. The Action commits it back after each run.
- Posts look like the last Pipedream Jobs version: the text in quotes, then a clickable
  link label (the URL itself is not typed out, so long URLs never use up the 300-character
  limit), then a clickable hashtag. Text that is too long is shortened and ends in "…".
- Links of the form `.../view?file=https://...` go straight to the external URL.

Safety limits:
- A feed that has never been run before only records its current items. It never posts
  its whole backlog.
- If a feed suddenly has more than 20 new items, for example because TAIR changed its link
  format, nothing is posted and the run fails so someone notices. Run the workflow in `seed`
  mode to accept the new items as already posted.
- At most 10 posts per feed per run. Any extra wait for the next run.

When TAIR's feeds can't be read:
- TAIR's website sometimes refuses a request (403 Forbidden) and works again on the next run.
  The run logs a warning and still succeeds. Nothing is lost, because the next run catches up.
- If a feed stays unreadable for an hour, the run fails, so GitHub sends an email. While the
  problem lasts, a run fails again every 6 hours. `state/feed_outages.json` keeps track of this.
- Bluesky login or posting errors fail the run right away.

## One-time setup

1. **Bluesky app password.** Sign in to the TAIR Bluesky account and go to
   Settings → Privacy and security → App passwords → Add App Password.
   Name it something like `github-rss`, and copy the password it shows.
2. The repository is **public** at https://github.com/tair/tair-rss-bluesky, which makes GitHub Actions free.
   Only people with write access (Settings → Collaborators and teams) can change it. The Bluesky password is an encrypted secret and can't be read.
3. **Add two secrets.** In the repository, go to Settings → Secrets and variables → Actions → New repository secret:
   - `BLUESKY_IDENTIFIER`: the account handle, `tairnews.bsky.social`
   - `BLUESKY_APP_PASSWORD`: the app password from step 1
4. **Check that it works.** On the Actions tab, open "Post TAIR RSS feeds to Bluesky", click
   "Run workflow" and choose mode `dry-run`. The log shows what would be posted. Nothing is posted.
5. The 5-minute schedule starts by itself. You can also run it now in mode `post`.

### Posts missed during the outage

`state/posted.json` was seeded with every item published **before 2026-12-04**, then checked
against @tairnews.bsky.social on 2026-12-21. One older job had never been posted
("Postdoctoral Researcher Position, Plant-Nematode-Microbe Interactions", dated 2026-12-02),
so it was left unmarked. The first real run posts the 9 items Bluesky is missing:
8 jobs and 1 event as of 2026-12-21. If you don't want those posted, run the workflow once in mode `seed`
**before** the first `post` run. That marks everything currently in the feeds as already posted.

## Running it on your own computer

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python post_feeds.py --dry-run
```

## Stopping it

- **Pause:** Actions tab → "Post TAIR RSS feeds to Bluesky" → ⋯ → **Disable workflow**. Re-enable the same way.
- **Emergency stop:** on bsky.app as tairnews, Settings → Privacy and security → App passwords → delete `github-rss`.
  To restart, create a new app password and replace the `BLUESKY_APP_PASSWORD` secret.
- Posts that already went out have to be deleted on Bluesky by hand.

## Costs and upkeep

- Actions are free for public repositories.
- Public repositories have scheduled workflows turned off after 60 days without activity. The
  workflow commits `state/posted.json` whenever it posts, which normally keeps it active. If it is
  turned off, GitHub emails a warning, and **Enable workflow** on the Actions tab turns it back on.
- If posting stops, the Actions tab shows the failed run and its error. GitHub emails a
  failed scheduled run to the person who last changed the workflow file.
- If the app password is revoked or changed, update the `BLUESKY_APP_PASSWORD` secret.
