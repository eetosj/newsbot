# Personal Discord news and jobs bot

The bot reads RSS/Atom feeds, public job boards and optional JSON listings.
It filters candidates and uses a local Ollama model
to assess relevance and check summaries against the source. SQLite saves the
queue between commands. By default, news and research go to the news channel.
Use [`--jobs`](#find-jobs-in-finland) at each stage for a separate jobs channel.
Each command runs once. The optional [Linux timer](#automatic-delivery) runs
the full pipeline for both channels every four hours.

Requires Python 3.11 or newer. Set up a project-local environment:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

## Automatic delivery

On Linux with a running systemd user session, configure the [Discord
channels](#discord-delivery), then run `bash setup-schedule.sh` from the
checkout. It sources a trusted local `.env` when present, prompts for a token
if necessary and checks Discord permissions without posting. It encrypts
the token with `systemd-creds --user` under `~/.config/newsbot/`. The user
service receives the credential at runtime. Run setup again to rotate it.

The timer runs at midnight, 04:00, 08:00, noon, 16:00 and 20:00 local time.
It catches up once after a missed run when the user session resumes.
Systemd keeps only one instance of the service running. The service uses
`config.example.json`, `newsbot.sqlite3` and the Python environment in this
checkout. Keep the checkout in place and Ollama available. Each pass checks
eight items per news feed, all jobs, up to 15 new evaluations per queue
and up to two deliveries per channel. Priority reviews get a separate
budget of 15. A failure in one queue leaves the other free to run.

```sh
systemctl --user list-timers newsbot.timer
journalctl --user -u newsbot.service -n 50
systemctl --user disable --now newsbot.timer
```

To collect, evaluate and preview both queues without Discord access, use
`.venv/bin/python -m newsbot.cycle --preview --database trial.sqlite3`. Use a
separate database for trials because this command saves evaluation results.

## Discord feedback

React to a bot post with 👍 or 👎. The next cycle reads the [Discord message](https://docs.discord.com/developers/resources/message#get-channel-message)
and saves current counts from everyone in that channel. The bot needs View
Channel and Read Message History for this step. No voter IDs are stored.
Removing a reaction changes the total on the next refresh. Ties are neutral.
The timer checks up to 24 messages per channel per run, oldest check first,
for 30 days after posting. A failed request keeps the last saved counts.

Each queue uses its own 200 most recent rated titles. Up to three similar
titles can help Ollama decide borderline cases. The configured topic and
job requirements take precedence. This is inference-time context and leaves
model weights unchanged. Only posts with confirmed message IDs can be tracked.
For a manual refresh with the Discord environment loaded, run
`.venv/bin/python -m newsbot.feedback` for news or add `--jobs` for jobs.

## Collect content

The CLI defaults to `config.example.json`. To customize it, copy it to the
git-ignored `config.json` and pass `--config config.json` to collection and evaluation.

```sh
.venv/bin/python -m newsbot --config config.example.json --database newsbot.sqlite3
```

For a short trial, add `--limit-per-source 1`. The collector runs once and stores matching candidates pending model evaluation,
and does not send external messages. Source failures are logged independently;
the command exits with code 1 if any feed failed, even if other feeds succeeded.

The `keywords` dictionary maps each topic to a list of equivalent search terms.
Both keys and terms match case-insensitively at word/phrase boundaries. Finnish
inflections need explicit terms (for example `tekoäly`, `tekoälyn`, `tekoälyä`);
matching does not stem words automatically.

Sources have `name`, `url`, optional `kind` (`news`, `research` or `job`), and optional
`enabled` (default true). The [example sources](SOURCES.md) include Yle, io-tech,
BBC Technology, MIT News, IEEE Spectrum, Quanta, Ars Technica, The Guardian and arXiv.

- News: attempt HTML main-body extraction, then filter the title and body. If
  extraction fails, filter the title and feed excerpt instead.
- Research: filter the title and feed abstract, without downloading the full paper.
- Before downloading articles, reject feeds' undated, future-dated, or outdated
  items. A modification date alone does not establish publication recency.
- The default age limits are 3 days for news and 14 days for papers, inclusive.
- Common tracking parameters and fragments are removed before duplicate checks;
  semantic query parameters are preserved. Existing URLs are not fetched again.
- Priority reevaluations block new collection until the evaluation layer handles
  them. Run evaluation first after resetting cooldowns, honoring the preference-change
  ordering requirement.

Requests have timeouts, size limits, and per-host spacing. Full-article extraction
is best effort: it rejects declared paywalls and very short extracted teasers, but
cannot guarantee every webpage's article is complete. There is no login or browser
automation fallback. Full-paper HTML/PDF retrieval is outside this step.

Each HTTP fetch has a **15-second whole-fetch deadline**, enforced by a separate
Python worker process. Expired or interrupted workers are killed and reaped, so
DNS, repeated connection attempts, redirects, and body reads cannot keep that
fetch running indefinitely. Article failures use the existing title/excerpt
fallback; feed failures are logged and the collector continues to other sources.
The worker uses the same Python interpreter and adds no dependencies.

Collection defaults to IPv4 because this setup's IPv6 connections to Yle and
Guardian stall while IPv4 succeeds. Set `"http": {"address_family": "auto"}`
in your JSON configuration to use normal system IPv4/IPv6 selection elsewhere.
The setting applies inside the isolated collection worker, including redirected
requests. It does not change system networking or the Ollama client's connections.
The selected family appears in each fetch-start log.

Terminal logs show each feed, each fetched URL, elapsed fetch times, and per-feed
stored counts. Ctrl+C exits cleanly with code 130, retaining already committed
articles. The deadline covers fetching, not extraction or the complete collection
pass: `--limit-per-source 10` applies to each feed and can still take several
minutes across many unavailable articles. Use `--limit-per-source 1` for a short
diagnostic run. Host spacing is separate from the HTTP deadline.

## Find jobs in Finland

The example searches for **tech internships and junior roles across Finland**.
It reads [11 sources](SOURCES.md#job-feeds) out of the box and can also import
[LinkedIn and Duunitori listings](#linkedin-and-duunitori). Each command below selects
only jobs, and none of these three commands sends a message.

```sh
.venv/bin/python -m newsbot --jobs
.venv/bin/python -m newsbot --jobs --evaluate
.venv/bin/python -m newsbot --jobs --deliver --preview
```

Run Ollama for the evaluation step. Review the preview before sending. In a
[live model check](MODEL_SETUP.md#job-evaluation-check) the model overstated
an optional duty even after verification. A small `--limit-per-source` can miss
matches because the collector applies it before filtering. If collection reports
`deferred_for_reevaluation`, run `--jobs --evaluate` first and collect again.
Priority reevaluations in the news queue never block job collection or vice versa.

### What counts as a technical job?

The default search looks at what the candidate will actually do. A hardware
company can have both relevant programming jobs and unrelated openings.

| Eligible work | Work to skip |
| --- | --- |
| Firmware, kernel and driver development, debugging code on real boards | Repairing devices, replacing parts, field service |
| Automating server provisioning or managing cloud systems | Installing servers, pulling cables and maintaining facilities |
| Testing software manually or with automation | Assembling equipment or running an occasional inventory script |
| Data engineering, technical analysis and cybersecurity | Procurement or project coordination in an IT department |

Two optional settings in [config.example.json](config.example.json) control
this distinction. If you have a separate config, copy the settings and the
updated `job_keywords` into it to use the same search.

- `job_excluded_titles` lists whole phrases that rule out a job at collection
  and again before evaluation. Matching ignores case, spacing and punctuation.
  Keep phrases specific. For instance, “data center technician” leaves a
  data center software engineer eligible. Collection reports these exclusions
  as `title_excluded`.
- `job_focus` describes which duties qualify. Ollama must identify a concrete
  responsibility in the description before accepting a job. A title alone
  is insufficient. Editing this setting affects pending jobs and later
  evaluations. Already queued and posted messages keep their existing status.

### Ranking accepted jobs

Before applying delivery limits, the bot ranks eligible jobs using
`job_ranking`. The match out of 100 is a preference score. It does not
estimate the probability of getting hired. Ties keep their queue order.

| Factor | Points | How to adjust |
| --- | --- | --- |
| Technical role | 15–40 | A match in the title gets the most weight, followed by a match in the summary. Edit `technical_roles`. |
| Experience | 0–25 | `max_experience_years` defaults to two. Higher stated requirements reduce the score. Simple English and Finnish year ranges are recognized. |
| Technologies | 0–20 | Each preferred technology in the title or summary earns 10. Mentions only in the full listing earn four each, capped at 10. Edit `technologies`. |
| Location | 0–15 | An empty `locations` gives all Finnish locations equal weight. Add city names to favor matches. |
| Reactions | −10 to +10 | Similar rated titles adjust the score within the 0–100 range. |

The score updates at preview and delivery time. Preference weights cannot
rescue a rejected job. Removing the `job_ranking` section leaves feedback
and original queue order as the only ordering factors. News and research
are ordered by reaction similarity when feedback is available.

### Cross-platform duplicates

The collector keeps the first matching vacancy when different sources agree
on employer, role and a Finnish city within 30 days. It normalizes case,
punctuation, trailing city names and company suffixes such as Oy. With no
confirmed shared city, it requires at least 20 shared words and 90 percent
word-set overlap. Different known cities stay separate. Public-sector
portals without a structured employer keep URL-only deduplication.

Preview and delivery also check existing queues, keeping the highest ranked
copy and hiding matches for already posted jobs before applying the limit.
The logs report these matches as `cross_postings`. A repost with a translated
title or different employer branding may still appear twice.

### Customize the search

To customize the search, edit these settings in your JSON file.

- Add RSS/Atom sources with `"kind": "job"`. The collector uses the title and
  feed content or description without fetching each listing page. For Teamtailor,
  `"country": "Finland"` excludes entries with a conflicting country. If the
  country field is absent, use a feed already scoped to your target area.
  Remove `country` for worldwide results from that feed.
- Use `"format": "ashby"` or `"format": "greenhouse"` for employer JSON
  boards. Include `?content=true` on Greenhouse URLs for descriptions.
  The country filter includes matching secondary offices and skips locations
  without a matching country. Source limits apply after this filter.
- `job_keywords` is separate from news topics. **Every group must match** the
  title or feed text. A group matches its key or any one alias. For example,
  `{"junior": ["trainee", "harjoittelija"], "technology": ["software", "ICT"]}`
  matches “ICT-harjoittelija” but skips “Senior software engineer”.
  The example sets `job_title_groups` to `["junior"]` so a senior job mentioning
  junior colleagues in its description won't qualify. Use `[]` to search all
  groups anywhere in the listing. Ollama checks the actual duties and level.
- The example sets `evaluation.job_max_age_days` to 35 to catch longer
  application periods. Omitting it uses 14 days. Publication dates are required.
  Kuntarekry and Valtiolle application deadlines appear in UTC. Listings that
  reach a known deadline are excluded from collection, pending work, preview
  and sends, including retries. Other feeds may lack a structured deadline.
  Check the original listing, especially after a delivery delay.

For **live delivery**, complete [Discord setup](#discord-delivery), then give
the same bot View Channel and Send Messages access to a second text channel.
Keep the bot token and news channel ID exported. Job delivery checks that both
channel IDs are valid and distinct before opening the database. It never falls
back to the news channel.

```bash
# Skip the next two lines if you already loaded both channel IDs.
read -r -p "Discord jobs channel ID: " DISCORD_JOBS_CHANNEL_ID
export DISCORD_JOBS_CHANNEL_ID
.venv/bin/python -m newsbot --jobs --deliver --limit-items 1
```

Omit `--limit-items 1` to send all due jobs. Existing news-only commands and
configs do not need a jobs channel. Previews never require credentials.

### LinkedIn and Duunitori

LinkedIn and Duunitori listings go to the **jobs Discord channel** through
the same collection, evaluation and delivery commands as employer feeds.
The bot reads a file or a compatible JSON feed that you provide. It does
not sign into either site, crawl their search pages or access a mailbox.

The example config looks for `job-listings.json` next to the config file.
Git ignores this file. The size limit is 5,000,000 bytes. If the file is absent,
collection continues with the other job sources. To try the import, use this
structure with a current listing and a direct link you are allowed to share.
Replace the illustrative values before running `--jobs`.

```json
{
  "jobs": [
    {
      "title": "Software Developer Trainee",
      "company": "Example Oy",
      "city": "Tampere",
      "country": "Finland",
      "published": "2026-12-07",
      "description": "Develop web features and write automated tests using Python.",
      "url": "https://fi.linkedin.com/jobs/view/REPLACE_WITH_JOB_ID"
    }
  ]
}
```

- Supply the title, company, description, publication date and direct HTTPS
  listing URL. The example country filter requires `"country": "Finland"`.
  City is optional. Include the actual duties in the description so the model
  has evidence to check its summary.
- LinkedIn links use `/jobs/view/<id>` or `/jobs/view/<slug>-<id>`.
  Duunitori links use `/tyopaikat/tyo/<slug>`. The bot removes tracking
  parameters and labels each post with the platform and employer.
- Use `YYYY-MM-DD` or an ISO 8601 timestamp with a UTC offset for `published`.
  Date-only values use midnight UTC for age checks. For an exact cutoff, add
  `application_deadline` with an offset, such as `2027-01-17T16:00:00+02:00`.
  Omit it if you only know the day.
- For automatic updates on each collection pass, replace the `file` field
  on the `listings` source with a `url` for an authorized feed with the same
  JSON structure. Use a URL without embedded credentials. The bot requests
  only the configured feed. It never follows links in its rows.

Use `--jobs --deliver --preview` to check the summaries and links. Run
`--jobs --deliver` with the Discord settings loaded to send due jobs once.
A URL already recorded as posted stays out of the queue on subsequent imports.

## Compare local models

See [the job classification benchmark](BENCHMARK.md) for the labeled replay,
GPU memory controls and measured results. The benchmark never posts messages.

## Evaluate pending content

Run Ollama on your machine and select an installed model using `ollama.model` in
your configuration or the `--model` option. Replace `YOUR_MODEL` with that name:

```sh
.venv/bin/python -m newsbot --evaluate --model YOUR_MODEL --limit-items 10
```

This project's configuration now selects the installed non-thinking model
`qwen3-instruct-local`. To evaluate a small batch with that default:

```sh
.venv/bin/python -m newsbot --evaluate --limit-items 3
```

The local validation returned a six-token JSON probe with no thinking trace.
It then evaluated a Finnish article and an English research abstract successfully
in a temporary database, with both responses ending normally. See
[MODEL_SETUP.md](MODEL_SETUP.md) for the selected model and verification details.

Evaluation operates on the existing database; it does not collect new feeds or
send Discord/Telegram messages. It checks publication age again so candidates
that waited too long cannot enter the delivery queue. Already queued and posted
items are not reevaluated. Date-excluded existing pending items return to cooldown
without a model call, so they do not permanently block priority reevaluation.

The `evaluation` section configures `news_max_age_days`, `research_max_age_days`, `job_max_age_days`,
and `rejection_cooldown_hours` (default 24). The `ollama` section configures `model`,
`base_url` (default `http://localhost:11434`), `timeout_seconds`, and `context_tokens`.
It also includes `think`, a boolean defaulting to `false`: supported models are
explicitly asked not to generate a thinking trace for these evaluations. Set it
to `true` to compare reasoning-enabled behavior later. Request logs show the
thinking setting; response logs show elapsed time, finish reason, and generated
token count. Incomplete responses still remain pending.
The selected model has been exercised locally; GPU suitability remains unverified.

The local client uses Ollama's [structured-output API](https://docs.ollama.com/capabilities/structured-outputs).
The standard decision has three fields.

```json
{"rejected": false, "reason": "Substantial discussion of AI", "summary": "A concise summary."}
```

- When `job_focus` is set, job postings also require `duty_quote`. For an
  acceptance, Python checks that the quoted passage appears in the supplied
  job description, ignoring case and whitespace. An unsupported acceptance
  stays pending. The quote is internal and never added to Discord messages.
- The model accepts central or substantial shared topic coverage, including
  technology legislation and social effects, and rejects incidental mentions.
  Partial news uses a more lenient
  threshold based on a concrete title/excerpt connection.
- Rejected items require `summary: null` and enter the configured cooldown.
- Accepted partial news requires `summary: null` and keeps its access notice.
- Accepted full news, paper abstracts and job listings receive a separate source-verification
  pass before their summary or preview can enter the delivery queue. Summaries stay
  within 1500 characters and use the source language.
- Source text is placed in a separate data message. Prompts instruct the model to
  ignore embedded instructions and avoid inventing information. Python supplies
  original titles, links, sources, and content notices; the model cannot override
  them through extra JSON fields.
- Reasons and summaries must use only supplied source information, without internet
  retrieval or facts from the model's background knowledge. Prompt rules preserve
  actors, attribution, meaning, uncertainty, and limitations, keep allegations as
  allegations, and prohibit unsupported causal or topic connections. These are
  model instructions; JSON validation does not verify factual accuracy.
- Malformed JSON, inconsistent decisions, unfinished responses, or request failures
  leave items pending and produce an error log. Server failures stop the batch;
  failed priority reevaluations also stop it so lower-priority items cannot bypass them.
- The same local model checks each draft in a fresh request containing the source
  and draft. Failed checks return specific issues to a separate revision request.
  Up to three revisions are allowed after the initial draft: at most four drafts
  are checked. Passing summaries are queued; four failed checks queue the relevant
  item's original link without a summary, with a saved omission notice. Source
  content kinds remain intact. API errors or invalid responses leave the article
  pending instead of triggering this fallback. Logs and result counters report
  verification checks, revisions, and omitted summaries.
- Verification reduces errors but the same model can repeat or overlook them.
  Existing ready items are not automatically rechecked.
- Full inputs are never silently shortened by this client. A conservative UTF-8
  byte budget reserves 2048 context tokens for output and formatting. Items exceeding
  it remain pending; increase `context_tokens` only to a value supported by your
  chosen model and hardware. This budget is not a model-specific tokenizer check.

The command exits with code 1 when an evaluation fails. Rejection reasons appear
in terminal logs; they are not stored as a separate database field. Comparing
information novelty with previously posted coverage remains unimplemented.

## Discord delivery

The bot sends messages on demand over HTTP. It can appear offline in the
Discord member list because it does not keep a [Gateway connection](https://docs.discord.com/developers/events/gateway)
open to publish its presence. Check the command output for delivery status.

Create a Discord application and install its bot in your server. Give it **View
Channels** and **Send Messages** access to the news text channel. Enable Developer
Mode in Discord's settings, then right-click the news channel and copy its channel
ID. See Discord's [bot setup guide](https://docs.discord.com/developers/quick-start/getting-started).
Discord also documents [how to copy channel IDs](https://support.discord.com/hc/en-us/articles/206346498).

The sender reads its token and channel IDs from the process environment.
If you have the local Bash setup file in the project root, run `source .env`
once per terminal session. It exports both channel IDs and prompts for the
token with hidden input if needed. The file is ignored by Git and the bot
does not load it automatically.

Without that file, set the values manually in Bash without putting the token
into command history.

```bash
read -r -s -p "Discord bot token: " DISCORD_BOT_TOKEN
printf '\n'
export DISCORD_BOT_TOKEN
read -r -p "Discord news channel ID: " DISCORD_NEWS_CHANNEL_ID
export DISCORD_NEWS_CHANNEL_ID
```

In that same terminal, verify the bot token and the View Channel and Send
Messages permissions for news and, if configured, jobs. This reads the
[channel permissions](https://docs.discord.com/developers/resources/channel#get-channel-member-permissions)
from Discord without posting messages or opening the database.

```bash
.venv/bin/python -m newsbot.check_discord
```

If the terminal stays blank, open a fresh Bash terminal and run
`bash ~/Desktop/newsbot/check-discord.sh` (adjust for your checkout path).
This Linux helper loads the local `.env` if present, waits for hidden token
input if prompted, then runs the read-only check with a 30-second limit.
It writes progress and the exit status to the git-ignored `discord-check.log`
in the project root. The token prompt is outside the log. A token entered
in the helper lasts only for that check.

To **post one test message per configured channel** after all permission checks
pass, run `bash check-discord.sh --send-test` from the project root. It uses
the production sender and records the Discord message IDs in
`discord-send-test.log`. It never opens the article database. Without this
flag, the helper only performs read-only checks.

Preview due ready messages locally first; this needs no credentials and sends no
requests:

```bash
.venv/bin/python -m newsbot --deliver --preview --limit-items 3
```

To send one ready item:

```bash
.venv/bin/python -m newsbot --deliver --limit-items 1
```

Omit `--limit-items` to process all due ready items. Delivery reads the selected config to enforce the same publication age
limits as collection. Preview filters out stale, future and undated items
before applying the limit. Live delivery repeats the check before each send
and retry. Skipped records remain in SQLite. A preview with a missing file
uses the built-in age limits and logs a warning. A live send requires a valid
config. Messages contain title, UTC publication date, optional
summary, optional source/omission notice, and the original link, in that order.
Missing fields are omitted. Messages over Discord's 2000-character limit remain
queued with an error; summaries are not silently shortened. Mentions in source
text cannot ping users or roles.

The standard-library HTTP client marks an article posted only after a successful
response containing a message ID for the configured channel. Connection failures
and server errors receive five retries after the initial attempt, with delays of
1, 2, 4, 8, and 16 seconds. Exhaustion ends the pass and saves a ten-minute break
for the channel and the failed article. That channel break also covers newly
queued items and survives restarting the command.

Discord's requested rate-limit delays override shorter waits. Waits over 60
seconds are saved rather than slept through. An exhausted quota reported on a
successful send ends the pass and saves its reset time. An invalid token,
permissions/channel error, or unconfirmed response stops the pass without marking
the remaining articles posted. These errors require correction before rerunning.
See Discord's [rate-limit rules](https://docs.discord.com/developers/topics/rate-limits)
and [Create Message API](https://docs.discord.com/developers/resources/message#create-message).

This command runs once: it does not automatically wake up after a break. Re-run it
after the saved deadline or let the next timer cycle retry. Exit code 1 reports delivery errors; a normal rate-limit pause is not an
error. Previewing does not change article statuses, though opening an older
database can migrate its schema and create the delivery-cooldown table.

Repeated sends use a stable nonce with Discord's short-window duplicate check.
This reduces duplicate messages after ambiguous failures, but is not an
exactly-once guarantee: a crash between sending and saving can still cause a
duplicate later. Existing ready summaries are not retroactively verified by the
sender; inspect old queued content before sending it.

Run the tests from the repository root:

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## Article lifecycle

`pending → cooldown → pending` for irrelevant articles, or
`pending → ready → posted` for relevant articles.

- `ArticleStore.add()` inserts metadata and retrieved content with an exact, unique
  URL. Duplicate collection preserves existing state.
- `reject()` sets a cooldown expiration. `pending()` releases expired cooldowns.
- `reset_cooldowns()` returns rejected articles to pending when preferences change.
  They appear first in `pending()` or `pending(jobs=True)`, even after a restart.
  Collection waits for priority reevaluations in the selected queue.
- `mark_ready()` persists the generated summary for delivery. Partial news must
  queue without a summary. Full articles, research abstracts and job postings require one unless
  explicitly queued with `summary_omitted=True` after verification exhaustion.
- `defer_delivery()` retains a queued summary and schedules its next attempt.
- `mark_posted()` must be called only after a successful Discord response.
- All timestamps must include a timezone and are stored in UTC. Publication and
  Discord delivery times are separate.

Use `ArticleStore` as a context manager to close the connection. The database's
parent directory must exist. A store connection is for one thread at a time, and
database transactions should never wrap external HTTP or model calls.

Records distinguish `full_article`, `partial_article`, `research_abstract`,
and `job_posting`. Older `job_alert` rows remain readable as title-only links.
Delivery includes access, abstract or job notices.
The first open migrates earlier databases transactionally to version 5, preserving
metadata, cooldowns, summary queues, retry times, priority, and posted state.

Storage does not verify Discord delivery itself. Sending and saving are separate
operations: a crash after sending but before saving can still cause a duplicate.
Normalized URLs are unique across both queues. The first stored item retains its
original kind and channel even if a different feed later lists the same URL.
