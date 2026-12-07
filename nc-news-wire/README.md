# NC News Wire

A self-updating, filterable feed of headlines from ~330 North Carolina news outlets
(newspapers, TV and radio stations, digital sites, newsletters, Substacks and blogs).

- **`feeds.csv`**: the outlet list, exported from the NC News Sources sheet. Edit this to add,
  remove or fix outlets. The `feed` column is optional; leave it blank and the script finds the
  RSS feed itself (or paste a feed URL to override).
- **`scripts/fetch.py`**: reads every outlet's feed, falling back to the BLOX search feed (Lee,
  Paxton and Adams papers) and then to homepage headlines. It tags each headline as local, state
  or national politics or news, sports, or opinion, drops obituaries, ads and newsletter links,
  keeps 7 days, and writes `site/data/items.json`.
- **`site/index.html`**: the website, with search plus filters for region, county, outlet type,
  outlet, topic, time window and paywall. Filters are saved in the URL, so a filtered view can
  be shared as a link.
- **`.github/workflows/update.yml`**: runs the fetcher about every 30 minutes and publishes the
  site to GitHub Pages. No server and no cost.

## One-time setup

1. Settings → Pages → **Source: GitHub Actions**.
2. Actions tab → **Update news feed** → **Run workflow** (or wait for the next half hour).
3. The site appears at `https://<owner>.github.io/<repo>/`.

Refresh on demand any time with **Run workflow**. Each run's per-outlet results are in
`data/status.json` on the site (`ok`, `mode` = feed/homepage, `n` items, `err`).

## Run locally

    pip install -r requirements.txt
    python scripts/fetch.py
    python -m http.server -d site 8000   # then open http://localhost:8000

## Notes

- Some sites block automated requests (Cloudflare checks, USA Today Co. papers, some NPR
  stations). They show up as failures in `status.json`; adding a `feed` URL in `feeds.csv`
  often fixes them.
- Topics are assigned with keyword rules, so expect some misfiles.
- Headlines link to the original stories; paywalled outlets are labeled.
