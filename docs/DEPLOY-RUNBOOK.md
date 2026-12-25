# Deploy runbook — sortinggeography.com

**Written 2026-09-12. Every command was checked against the wrangler actually installed on
Ra'uf's machine (4.74.0) using its own `--help`, and every dashboard/DNS step against the
current Cloudflare and Resend documentation on that date. Nothing here is from memory.**

## Where this came from, and what was stale in it

Ra'uf asked whether there was a saved process from Sorting History. **There is** —
`sortinghistory-website/docs/tech-spec-email-capture.md` plus three stories under
`docs/stories/MKT-001.*`. What carries over unchanged, and what does not:

| from the saved spec | status |
|---|---|
| KV namespace named `LAUNCH_EMAILS`, key = email, value = JSON metadata | **carried over** |
| `/api/subscribe` validates, stores, returns JSON; duplicates are idempotent 200s | **carried over** |
| `/api/export-emails` behind a secret (`Authorization: Bearer`), returns CSV | **carried over** (secret moved from `?key=` to header) |
| Free-tier headroom: KV 1,000 writes/day, 100,000 reads/day, 1 GB; Workers 100,000 req/day | **carried over** — a pre-launch list will never approach it |
| Rollback: revert the form to a mailto link | **carried over** |
| **Cloudflare PAGES Functions, `wrangler pages dev`, "bind KV to Pages project"** | **STALE.** The Sorting History site has since migrated to a **Worker with static assets** (`main = "src/worker.js"` + `[assets]`), which is what this repo mirrors. Following the saved spec literally would build the previous architecture. |
| **Hash the IP for duplicate detection** | **NOT carried over, deliberately.** The shipped Sorting History worker stores no IP at all, and neither does this one — the email is the KV key, so duplicates need no second signal. Less data is the better answer. |
| The domain, the certificate and the Resend setup | **ABSENT from the saved spec.** That is the part below, and the part Ra'uf was missing. |

## Before you start

- `wrangler` is already installed: **4.74.0** (`/opt/homebrew/bin/wrangler`). 4.131.1 exists;
  every command below is verified against 4.74.0, so upgrading is optional. If you do upgrade
  (`brew upgrade wrangler` [UNVERIFIED — not run]), re-check `wrangler kv namespace --help`,
  because that command's spelling has changed across major versions before.
- `sortinggeography.com` is **already bought and already delegated to Cloudflare** — its
  nameservers are `magdalena.ns.cloudflare.com` and `ram.ns.cloudflare.com`, the same pair as
  `sortinghistory.com`, so it is in the same account. It currently has **no A record**: nothing
  is served. Verified with `dig` on 2026-09-12.
- `npx --yes wrangler@4.74.0 deploy --dry-run` already passes in this repo: config valid, both bindings resolve,
  8.10 KiB upload. So only the account steps remain.

---

## Step 1 — Log in (only Ra'uf can do this)

```sh
wrangler login
```

Opens a browser for Cloudflare OAuth. It cannot be scripted, which is why it is step one and
why it is his.

Check it took:

```sh
wrangler whoami
```

## Step 2 — Create the two KV namespaces

`--binding` plus `--update-config` writes the returned id straight into `wrangler.toml`, which
is why the file ships with `PLACEHOLDER_FILL_ON_FIRST_DEPLOY` rather than a hand-copied id.

```sh
wrangler kv namespace create LAUNCH_EMAILS --binding LAUNCH_EMAILS --update-config
wrangler kv namespace create LAUNCH_EMAILS --binding LAUNCH_EMAILS --update-config --preview
```

Then **read `wrangler.toml` and confirm both `id` and `preview_id` are real ids**, not the
placeholder. If `--update-config` did not write them (it is newer than some wrangler builds),
paste them in by hand — the command prints them.

## Step 3 — Set the three secrets

```sh
wrangler secret put EXPORT_SECRET        # paste a long random string; this guards the CSV export
wrangler secret put UNSUBSCRIBE_SECRET   # another long random string; signs every unsubscribe link
wrangler secret put RESEND_API_KEY       # from resend.com — the same account Sorting History uses
```

`UNSUBSCRIBE_SECRET` (Story 18.5): each email's unsubscribe link carries a signature of the
address made with it, so nobody can remove someone else's address. Without it the worker
sends no email at all (there would be no honest unsubscribe link). **Never change it once mail
has gone out**: every link already sent would stop working (those people can still write to
support@, and the privacy page says so).

Each prompts for the value on stdin and stores it encrypted; neither is ever written to the repo.

`EXPORT_SECRET` is load-bearing: the worker refuses the export outright when it is unset
(`if (!env.EXPORT_SECRET || ...)`), so a missing secret cannot be matched by a missing key and
publish the list.

## Step 4 — Deploy

**Before every deploy** (Story 18.9, review F3): the privacy and support pages must
describe the game's main as it is. This reads the game repo's `origin/main` (fetch it
first) and fails if `src/features.json` claims a feature main lacks, or misses one main
has. It cannot run in this public repo's CI, because the game repo is private, so it is
this step and it is not optional: no game repo, no deploy.

**One wrangler, pinned: `npx --yes wrangler@4.74.0`** (team-lead 2026-11-19). The same
version runs CI's "Every page as the real worker sends it" (`scripts/test_served.mjs`), so
what is tested is what deploys. Do not use a bare `wrangler` (Homebrew may have moved it) or
`wrangler@3`. `scripts/check_wrangler_pin.py` (CI) fails if this line and `ci.yml` ever name
different versions; change both together.

Everything runs in one `( set -e ... )` block: the first check that fails stops the deploy.

```sh
(
set -e
git -C ../Sorting-Geography fetch origin
GAME_REF=$(git -C ../Sorting-Geography rev-parse --verify origin/main)   # one exact version for every line below
python3 scripts/build_features.py --game ../Sorting-Geography --ref "$GAME_REF"
python3 scripts/build_i18n.py --game ../Sorting-Geography --ref "$GAME_REF"     # site languages match the game; prints what it serves (18.4)
python3 scripts/game_accuracy.py --game ../Sorting-Geography --ref "$GAME_REF"   # the game's own accuracy check must pass
python3 scripts/build_sheets.py --check --game ../Sorting-Geography --ref "$GAME_REF"   # country sheets match dataset, licences and kCountrySheetCountries (18.6)
python3 scripts/check_sheet_links.py --game ../Sorting-Geography --ref "$GAME_REF"   # the app links only to sheets the site has (20.9)
npx --yes wrangler@4.74.0 deploy
python3 scripts/check_live.py          # after: pages 200, no HTML comment served, MX
)
```

`wrangler.toml` already carries both custom domains:

```toml
[[routes]]
pattern = "sortinggeography.com"
custom_domain = true

[[routes]]
pattern = "www.sortinggeography.com"
custom_domain = true
```

With `custom_domain = true` **Cloudflare creates the DNS records and issues the certificates
itself** — there is no dashboard step. `www` is listed separately on purpose: Cloudflare matches
a custom domain exactly, so a Worker attached to `sortinggeography.com` does **not** receive
`www.sortinggeography.com`.

The dashboard equivalent, if it is ever needed:
**Workers & Pages → the Worker → Settings → Domains & Routes → Add → Custom Domain.**

Then check it:

```sh
dig +short sortinggeography.com A          # should now return Cloudflare addresses
curl -sI https://sortinggeography.com/ | head -1
curl -sI https://sortinggeography.com/index.html | head -1   # expect 301 to /
```

The certificate can take a few minutes on a brand-new hostname.

## Step 5 — Verify the sending domain in Resend

**Do this before the site is announced anywhere.** Until it is done Resend rejects the send
while the visitor is still told they are on the list — the signup is stored, so nothing is
lost, but the confirmation never arrives.

The sender is `hello@sortinggeography.com`, matching `hello@sortinghistory.com`.

1. **resend.com → Domains → Add Domain →** `sortinggeography.com`.
2. Resend shows three records. Add them in **Cloudflare → sortinggeography.com → DNS**:

| Type | Name | Value | Notes |
|---|---|---|---|
| `MX` | `send` | the mail server Resend shows | Priority `10`, TTL Auto |
| `TXT` | `send` | Resend's SPF value | TTL Auto |
| `TXT` | `resend._domainkey` | Resend's DKIM value | TTL Auto, **Proxy status: DNS only** |

3. **Two gotchas, both from Resend's own Cloudflare guide:**
   - **Strip the domain from the record name.** Resend displays `send.sortinggeography.com`;
     paste only **`send`**. Cloudflare appends the zone itself, and pasting the full name
     creates `send.sortinggeography.com.sortinggeography.com`.
   - **DKIM must be DNS-only (grey cloud), not proxied**, or Cloudflare returns error
     **code 1004**.
4. Back in Resend, click **Verify DNS Records**. Usually minutes; Resend allows up to 72 hours.

Resend recommends a subdomain sender (`updates.example.com`) to isolate sending reputation.
**Not adopted**, to match Sorting History — noted so the choice is visible rather than assumed.

### Then: the welcome for everyone who signed up before the key (Story 18.5)

Signups made before `RESEND_API_KEY` existed are stored but were never welcomed. Once
Resend shows the domain **Verified** and Step 6 has proved one real welcome arrives, send
the rest. Dry run first (counts, sends nothing), then send; each call sends at most 40, so
repeat until `remaining` is 0. The key goes in the POST body, never the URL (URLs land in
logs). A failed send stays waiting and is retried by the next call; nobody gets it twice.
No more than `DAILY_SEND_CAP` welcomes go out per UTC day, signups and backlog together
(`wrangler.toml` `[vars]`, 90, under Resend's free plan, "limited to 100 emails per day", 3,000 a month;
any later launch-day mailing must send through `sendViaResend` in `src/mail.js` and shares the same total; raise the cap only with a paid plan).
When the answer says `"capReached": true`, the rest are not failures: run it again tomorrow.
Each call pauses about 0.6 s between sends (Resend also limits requests per second), so a full call of 40 takes about 24 s; let it finish.

```sh
read -rs SECRET   # paste EXPORT_SECRET, then Enter
curl -s -X POST https://sortinggeography.com/api/send-welcome-backlog -F key="$SECRET"            # {"dryRun":true,"waiting":N}
curl -s -X POST https://sortinggeography.com/api/send-welcome-backlog -F key="$SECRET" -F send=1  # {"sent":..,"failed":..,"remaining":..}
```

## Step 6 — Prove the whole path end to end

```sh
# a real signup
curl -s -X POST https://sortinggeography.com/api/subscribe \
  -F 'email=rauf+launchtest@example.com' | python3 -m json.tool

# it is stored
wrangler kv key list --binding LAUNCH_EMAILS | head

# the export refuses a wrong key, and works with the right one
curl -sI -H 'Authorization: Bearer wrong' https://sortinggeography.com/api/export-emails | head -1   # expect 401
curl -s  -H "Authorization: Bearer $EXPORT_SECRET" https://sortinggeography.com/api/export-emails | head -3

# a link without the right signature is refused, and deletes nothing
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  'https://sortinggeography.com/api/unsubscribe?email=rauf+launchtest@example.com&t=wrong'   # expect 403
```

Then open the welcome email at the real inbox, tap **Unsubscribe**, and press the button on
the page (opening the link alone deletes nothing, so mail scanners cannot unsubscribe anyone).
Unsubscribing DELETES the address rather than flagging it:

```sh
wrangler kv key list --binding LAUNCH_EMAILS | grep -c launchtest   # expect 0
```

Check the confirmation email actually arrived at a real address — a 200 from `/api/subscribe`
proves only that the address was **stored**. The send is fire-and-forget inside `ctx.waitUntil`
precisely so a mail failure never fails a stored signup, which means a broken Resend setup is
**silent on the response**. This is the one step that cannot be checked from a status code.

## Step 7 — Regenerate the credits page at the current dataset

Required, not decoration: World Bank WDI, Our World in Data and GeoNames all ship under CC BY,
which obliges attribution.

```sh
python3 scripts/build_credits.py --game ../Sorting-Geography
```

## Site languages (Story 18.4)

The words of each language's pages come from `src/i18n/site_<x>.arb` (`site_pt_PT.arb`: the app's
naming). The English is written here, in `src/i18n/site_en.arb`, and must be byte-identical on the
game's main at `pipeline/translation/site/site_en.arb`. The translations are made on the game side
(the night drafts them, 8.33; verify writes them to the game's main) and pulled here.

A language's pages are **built** as soon as its verified strings are on the game's main, and
**served** only once the game's `locales.json` says `shipped`. Until then the folder is in
`.assetsignore`: a 404, not linked, not in the sitemap, no hreflang to it.

**After each language ships (the named step, release runbook 20.11):**

```sh
git -C ../Sorting-Geography fetch origin
python3 scripts/build_i18n.py --pull ../Sorting-Geography   # on a branch: copies the strings, serves what shipped
python3 scripts/build_i18n.py --game ../Sorting-Geography   # "Serving: /de/ ..." says exactly what goes live
```

Commit, review, merge, then deploy (Step 4) and run `check_live.py`: the language's page must answer 200.

## Security headers and the CSP (Story 18.10)

Every response carries the headers in `src/security.js`, the one list (never per page):
HSTS `max-age=31536000` (no `includeSubDomains` yet), `Referrer-Policy:
strict-origin-when-cross-origin`, `X-Content-Type-Options: nosniff`, `X-Frame-Options:
SAMEORIGIN`, an enforced `frame-ancestors 'self'`, and a **report-only** CSP trimmed to what the
site loads (only our own scripts, styles, images and `fetch('/api/subscribe')`). After a deploy,
`scripts/check_live.py` checks the live headers equal that list.

**Switching the CSP to enforcing, about a week after the deploy that ships it:**

1. Read the reports: Cloudflare dashboard → Workers & Pages → `sortinggeography-website` → Logs,
   search `csp-report` (each logged at most 2000 characters; nothing is stored).
2. A report from our own pages means the CSP is missing something: fix the page or widen the
   directive in `src/security.js`, with a test, and wait again. Reports from browser extensions
   (`chrome-extension:`, `moz-extension:` sources) are noise.
3. With a quiet week, move `CSP_REPORT_ONLY` into `Content-Security-Policy` (keep `report-uri`),
   update `scripts/test_security.mjs`, review, deploy, run `check_live.py`.

## Still owed on this site, separately from deploying it

- `privacy.html` is a **draft** and must be finalised against the shipping build before store
  submission. It now discloses the signup, the storage, that Resend sees the address, and that
  unsubscribing deletes it.
- No app screenshots yet. Sorting History has `docs/stories/MKT-002.1.story.app-screenshots-for-website.md`
  and `scripts/capture-screenshots.sh` for exactly this — reuse it rather than inventing one,
  and remember no simulator may be touched without Ra'uf's say-so.
