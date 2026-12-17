# Deal monitor

Checks pawn-shop categories every 15 minutes on GitHub's servers and sends you a
phone notification (ntfy app) when a new product appears above your price limit.
Your phone or PC doesn't need to be on.

## 1. Set up notifications (2 min)

1. Install the free **ntfy** app (Play Store / App Store).
2. Tap **+** and subscribe to a topic name you make up, e.g. `ivan-deals-x7k29q`.
   Anyone who knows the name can read the alerts, so make it hard to guess.

## 2. Put the files on GitHub

1. Make a free account on github.com → **New repository** → name it e.g.
   `deal-monitor` → choose **Public** (unlimited free minutes; your token stays
   hidden) → tick "Add a README" → Create.
2. **Add file → Upload files** → upload `monitor.py`, `config.json`,
   `requirements.txt`.
3. **Add file → Create new file** → type the name
   `.github/workflows/monitor.yml` (the slashes create the folders) → paste the
   contents of `monitor.yml` → Commit.

## 3. Add the secrets

Repo → **Settings → Secrets and variables → Actions → New repository secret**:

- `NTFY_TOPIC` = your topic name, exactly as in the app

## 4. Start it

Repo → **Actions** tab → enable workflows if asked → **Deal monitor** →
**Run workflow**. After a minute or two, you should get the message
"✅ Monitoring started". The first run saves what's in the shops right now
without alerting you. After that, it runs by itself every ~15 minutes.

## Changing things

Edit `config.json` on GitHub (pencil icon):

- `"check": "daily"` – check that category only once a day, just after midnight
  (Bulgarian time), and send its new items then. Right now this is set for
  Доверие phones. Remove the line to check it every 15 minutes again.
- `min_price` – the minimum price in € (0 = alert for everything)
- to add a category, copy a block from the same shop and change `name` and the
  URL. Every `name` must be different.

## Good to know

- **Bot check:** lihvari.com and zalojna24.bg show a "Please wait while your
  request is being verified…" page to some visitors. If they show it to the
  monitor, you'll get one ⚠️ message a day and those shops are skipped. The
  Доверие shop isn't affected.
- The **Actions** tab shows a log of every run, including how many products
  each category had. That's the place to look if something seems off.
- GitHub sometimes runs scheduled jobs a few minutes late.
- Private repo instead of public? Change `*/15` to `*/30` in `monitor.yml`,
  or you'll run past the free monthly minutes.
