"""Post new items from TAIR's RSS feeds to Bluesky.

Replaces the Pipedream workflows "TAIR Jobs/News/Events RSS feed to Bluesky"
(Pipedream Workflows shut down on 2026-12-04). The post format follows the last
version of the Pipedream Jobs workflow:

    "<text>"

    Read more here        <- clickable link (the URL itself is not typed out)

    #PlantSciJobs         <- clickable hashtag

Which items have already been posted is kept in state/posted.json, which the
GitHub Action commits back to the repository after each run.

Usage:
    python post_feeds.py                 # post new items (needs BLUESKY_* env vars)
    python post_feeds.py --dry-run       # show what would be posted; changes nothing
    python post_feeds.py --seed          # mark everything in the feeds as posted, post nothing
    python post_feeds.py --seed-before 2026-12-04
                                         # mark items published before that date as posted;
                                         # newer ones are left to be posted by the next normal run
"""

import argparse
import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
from pathlib import Path

import feedparser
import regex
import requests

HERE = Path(__file__).resolve().parent
FEEDS_FILE = HERE / "feeds.json"
STATE_FILE = HERE / "state" / "posted.json"
OUTAGE_FILE = HERE / "state" / "feed_outages.json"  # feeds that can't be read right now

BSKY_SERVICE = "https://bsky.social"
MAX_GRAPHEMES = 300  # Bluesky's post length limit, counted in graphemes

# Safety limits. If a feed suddenly shows many "new" items (for example because TAIR
# changed its link format), stop instead of flooding the Bluesky account.
MAX_NEW_PER_FEED = 20   # more new items than this in one feed: post nothing, fail the run
MAX_POSTS_PER_RUN = 10  # per feed; any extra wait for the next run


# TAIR's website now and then refuses a request (403) and works again on the next run. Fail the
# run, which makes GitHub send an email, only when a feed has been unreadable for this long.
# While it stays unreadable, fail again only every OUTAGE_REPEAT.
OUTAGE_ALERT_AFTER = dt.timedelta(hours=1)
OUTAGE_REPEAT = dt.timedelta(hours=6)


# ---------- feed items ----------

def item_key(entry):
    """A stable id for a feed item. The jobs and events feeds have empty <guid>s and
    some repeated links, so use guid when present, otherwise link + title."""
    guid = (entry.get("id") or "").strip()
    if guid:
        return "guid:" + guid
    raw = (entry.get("link") or "").strip() + "\n" + (entry.get("title") or "").strip()
    return "lt:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()


def published(entry):
    """Publication time, or None. Some items have pubDate "Invalid Date"."""
    raw = entry.get("published")
    if not raw:
        return None
    try:
        return email.utils.parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None


def clean_text(s):
    """Remove HTML tags and entities (News titles are HTML) and collapse whitespace."""
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]*>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def link_for(entry):
    """External postings come through as .../view?file=https://...; link to the real URL."""
    link = entry.get("link") or ""
    if "file=http" in link:
        link = link.split("file=", 1)[1]
    return re.sub(r"\s+", "", link)


def fetch_feed(feed):
    resp = requests.get(feed["url"], timeout=60, headers={"User-Agent": "tair-rss-bluesky"})
    resp.raise_for_status()
    parsed = feedparser.parse(resp.content)
    if not parsed.entries:
        raise RuntimeError(f"feed {feed['name']} returned no items")
    return parsed.entries


# ---------- post text ----------

def graphemes(s):
    return regex.findall(r"\X", s)


def build_post(feed, entry):
    text = clean_text(entry.get(feed["text_field"]) or entry.get("title"))
    label = feed["link_label"]
    tag = "#" + feed["hashtag"]
    suffix = f"\n\n{label}\n\n{tag}"

    body = f'"{text}"{suffix}'
    if len(graphemes(body)) > MAX_GRAPHEMES:
        room = max(MAX_GRAPHEMES - len(graphemes(f'"…"{suffix}')), 0)
        body = f'"{"".join(graphemes(text)[:room]).rstrip()}…"{suffix}'

    url = link_for(entry)
    facets = [
        {"index": byte_range(body, label),
         "features": [{"$type": "app.bsky.richtext.facet#link", "uri": url}]},
        {"index": byte_range(body, tag),
         "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": feed["hashtag"]}]},
    ]
    return body, facets


def byte_range(text, part):
    """Bluesky facets are positioned in UTF-8 bytes, not characters."""
    start_char = text.rindex(part)
    start = len(text[:start_char].encode("utf-8"))
    return {"byteStart": start, "byteEnd": start + len(part.encode("utf-8"))}


# ---------- Bluesky ----------

class Bluesky:
    def __init__(self, identifier, app_password):
        r = requests.post(f"{BSKY_SERVICE}/xrpc/com.atproto.server.createSession",
                          json={"identifier": identifier, "password": app_password}, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"Bluesky login failed ({r.status_code}): {r.text[:300]}")
        data = r.json()
        self.did = data["did"]
        self.headers = {"Authorization": f"Bearer {data['accessJwt']}"}

    def post(self, text, facets):
        record = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "facets": facets,
            "langs": ["en"],
            "createdAt": dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        }
        r = requests.post(f"{BSKY_SERVICE}/xrpc/com.atproto.repo.createRecord",
                          headers=self.headers, timeout=30,
                          json={"repo": self.did, "collection": "app.bsky.feed.post",
                                "record": record})
        if r.status_code != 200:
            raise RuntimeError(f"Bluesky post failed ({r.status_code}): {r.text[:300]}")
        return r.json()["uri"]


# ---------- state ----------

def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text())
    return {}


def save_state(state):
    STATE_FILE.parent.mkdir(exist_ok=True)
    out = {name: sorted(set(keys)) for name, keys in sorted(state.items())}
    STATE_FILE.write_text(json.dumps(out, indent=1) + "\n")


def load_outages():
    if OUTAGE_FILE.exists():
        return json.loads(OUTAGE_FILE.read_text())
    return {}


def save_outages(outages):
    OUTAGE_FILE.parent.mkdir(exist_ok=True)
    OUTAGE_FILE.write_text(json.dumps(outages, indent=1, sort_keys=True) + "\n")


def note_outage(outages, name, now):
    """Record that a feed could not be read. Returns (time since the first failure,
    whether this run should fail and so alert someone)."""
    rec = outages.setdefault(name, {"since": now.isoformat()})
    down = now - dt.datetime.fromisoformat(rec["since"])
    last = rec.get("alerted")
    due = down >= OUTAGE_ALERT_AFTER and (
        last is None or now - dt.datetime.fromisoformat(last) >= OUTAGE_REPEAT)
    if due:
        rec["alerted"] = now.isoformat()
    return down, due


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print posts; post and save nothing")
    mode.add_argument("--seed", action="store_true", help="mark all current items as posted")
    mode.add_argument("--seed-before", metavar="YYYY-MM-DD",
                      help="mark items published before this date as posted")
    ap.add_argument("--feed", help="only this feed (name from feeds.json)")
    args = ap.parse_args()

    feeds = json.loads(FEEDS_FILE.read_text())
    if args.feed:
        feeds = [f for f in feeds if f["name"] == args.feed]
        if not feeds:
            sys.exit(f"no feed named {args.feed!r} in feeds.json")

    cutoff = None
    if args.seed_before:
        cutoff = dt.datetime.fromisoformat(args.seed_before).replace(tzinfo=dt.timezone.utc)

    state = load_state()
    outages = load_outages()
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    bsky = None
    problems = []

    for feed in feeds:
        name = feed["name"]
        try:
            entries = fetch_feed(feed)
        except Exception as e:  # one broken feed should not stop the others
            down, alert = note_outage(outages, name, now)
            msg = f"{name}: could not read feed (failing for {int(down.total_seconds() // 60)} min): {e}"
            if alert or args.seed or cutoff:  # someone running a seed needs to know at once
                problems.append(msg)
            else:
                print(f"::warning::{msg}. Will try again next run.")
            continue
        if outages.pop(name, None):
            print(f"[{name}] feed is readable again")

        seen = set(state.get(name, []))

        if args.seed or cutoff:
            for e in entries:
                when = published(e)
                # Items with no usable date count as old.
                if args.seed or when is None or when < cutoff:
                    seen.add(item_key(e))
            state[name] = list(seen)
            left = sum(item_key(e) not in seen for e in entries)
            print(f"[{name}] seeded: {len(seen)} items marked as posted, {left} left to post")
            continue

        if name not in state:
            # A feed with no history: never post its whole backlog by accident.
            state[name] = [item_key(e) for e in entries]
            print(f"[{name}] first run: recorded {len(entries)} existing items, posted none")
            continue

        new = [e for e in entries if item_key(e) not in seen]
        # Oldest first, so the Bluesky timeline reads in order.
        new.sort(key=lambda e: published(e) or dt.datetime.min.replace(tzinfo=dt.timezone.utc))
        if not new:
            print(f"[{name}] nothing new")
            continue
        if len(new) > MAX_NEW_PER_FEED:
            problems.append(
                f"{name}: {len(new)} new items at once (limit {MAX_NEW_PER_FEED}); posted none. "
                "If this is expected, run the workflow with mode 'seed' or 'seed-before'.")
            continue

        for e in new[:MAX_POSTS_PER_RUN]:
            text, facets = build_post(feed, e)
            if args.dry_run:
                print(f"[{name}] WOULD POST ({len(graphemes(text))} graphemes) -> {link_for(e)}\n{text}\n")
                continue
            if bsky is None:
                ident = os.environ.get("BLUESKY_IDENTIFIER")
                pw = os.environ.get("BLUESKY_APP_PASSWORD")
                if not ident or not pw:
                    sys.exit("BLUESKY_IDENTIFIER and BLUESKY_APP_PASSWORD must be set")
                bsky = Bluesky(ident, pw)
            try:
                uri = bsky.post(text, facets)
            except Exception as ex:
                problems.append(f"{name}: {ex}")
                break
            seen.add(item_key(e))
            state[name] = list(seen)
            save_state(state)  # save after every post so a failure never causes a repost
            print(f"[{name}] posted {uri}: {clean_text(e.get('title'))}")
        if len(new) > MAX_POSTS_PER_RUN:
            print(f"[{name}] {len(new) - MAX_POSTS_PER_RUN} more will be posted next run")

    if not args.dry_run:
        save_state(state)
        save_outages(outages)

    if problems:
        print("\nPROBLEMS:\n- " + "\n- ".join(problems), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
