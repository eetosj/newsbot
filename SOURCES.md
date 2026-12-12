# News, research and job sources

The example uses 14 news and research feeds and 11 job sources. Edit
[config.example.json](config.example.json) or copy it to `config.json` and
pass `--config config.json` to collection and evaluation.

## News and research

| Source | Coverage | Feed or reference |
| --- | --- | --- |
| Yle | Finnish general news, science and English-language reporting on Finland | [Feed directory](https://yle.fi/rss) |
| io-tech | Finnish technology and hardware coverage | [RSS](https://www.io-tech.fi/feed/) |
| BBC Technology | Technology reporting and public policy | [RSS](https://feeds.bbci.co.uk/news/technology/rss.xml) |
| IEEE Spectrum | Engineering, emerging technologies and expert commentary | [RSS](https://spectrum.ieee.org/feeds/feed.rss) |
| MIT News | AI research reported by the university | [RSS](https://news.mit.edu/rss/topic/artificial-intelligence2) |
| Quanta Magazine | Mathematics, computer science and basic science | [RSS](https://www.quantamagazine.org/feed/) |
| Ars Technica | Technology, policy and science | [Feed directory](https://arstechnica.com/rss-feeds/) |
| The Guardian | International, technology and science reporting | [RSS guide](https://www.theguardian.com/help/feeds) |
| arXiv | AI, machine learning and mathematics preprints | [RSS documentation](https://info.arxiv.org/help/rss.html) |

MIT News is an institutional source. Treat its reporting as coming from the
university involved. IEEE Spectrum also publishes opinion pieces. The model
is asked to preserve attribution. The arXiv feeds provide abstract previews
only. A preprint's appearance on [arXiv](https://info.arxiv.org/about/index.html)
does not establish peer review.

Helsingin Sanomat remains a candidate. The tested feed endpoint returned
HTTP 404 on 2026-12-12. News pages can be inaccessible even if a feed works.
In that case the bot uses the headline and excerpt with an access notice.

## Job feeds

The example targets tech internships and junior roles across Finland.

| Source | Coverage | Publication and location data |
| --- | --- | --- |
| [Valtiolle](https://valtiolle.fi/fi/tyopaikat/?format=rss) | State jobs and internships | RSS publication and application deadline |
| [Kuntarekry](https://kuntarekry.fi/fi/tyopaikat/?format=rss) | Municipal and regional employers | RSS publication and application deadline |
| [NAPA](https://jobs.napa.fi/jobs.rss) and [Vuono Group](https://vuonogroup.teamtailor.com/jobs.rss) | Maritime software, software consulting and data | Teamtailor RSS publication, city and country when present |
| [Ashby](https://developers.ashbyhq.com/docs/public-job-posting-api) | Reaktor, ICEYE, Supercell, Hoxhunt and Verda | Listed openings with `publishedAt`, primary and secondary office countries |
| [Greenhouse](https://developers.greenhouse.io/job-board.html) | Wolt and Smartly | `first_published`, location and optional application deadline |

The public-sector feeds expose `kr:enddate` with a UTC offset. They lack
structured country data, so Finnish coverage relies on the choice of feed.
See the [Kuntarekry employer guide, section 4.1](https://kuntarekry.fi/site/assets/files/157676/kuntarekry_fi_tyonantajan_kayttoopas.pdf#page=17)
for search-specific RSS feeds and [Teamtailor’s RSS guide](https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide)
for other employers. Collection reads one response per source. It does not
monitor withdrawal of previously queued vacancies or submit applications.

## LinkedIn and Duunitori

The optional [JSON import](README.md#linkedin-and-duunitori) accepts
listings from a local file or a compatible feed you have permission to use.
The collector reads the supplied descriptions and original publication dates.
It does not search the platforms independently. See
[LinkedIn’s agreement](https://www.linkedin.com/legal/user-agreement) and
[Duunitori’s terms](https://duunitori.fi/compliance/en/terms-of-service).
Tracking variants of the same listing share one URL. For listings with different URLs, see the
[cross-platform checks](README.md#cross-platform-duplicates).

## Verification on 2026-12-12

- A five-item-per-source trial across all 14 news and research feeds checked
  60 entries and stored 21 candidates. Both arXiv feeds returned no entries
  during this trial. An earlier live run on the original feeds stored three
  abstracts.
- The 11 job sources returned 908 entries after employer country filters.
  The example title and keyword filters retained 13 candidates. Both collection
  passes used temporary SQLite databases and reported zero source errors.
- A second job pass also included two manually selected public listings,
  one from LinkedIn and one from Duunitori. The same filters retained 15
  of 910 entries, including both imports. The model evaluated both jobs and
  checked their summaries against the supplied descriptions. Discord confirmed
  both job posts along with a Verda vacancy and two news articles.
