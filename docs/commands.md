# fcrawl command reference

Every command prints its full option list with `--help`. This page covers what each command is for and the options that matter. Most commands also take `-o FILE` (save), `--json`, `--copy` (clipboard), `--pretty/--no-pretty` (plain output is automatic when piped), `--no-cache` and `--cache-only`.

Costs are given in gateway credits. Commands with no cost listed are free: they use yt-dlp or public JSON endpoints.

## scrape — a page as markdown

```bash
fcrawl scrape URL --save-temp            # save to a temp file, print `RESULT path=…`
fcrawl scrape URL --article --no-links   # article text only (not for API docs: too aggressive)
fcrawl scrape URL --raw --wait 5000      # no filtering, let JavaScript render first
fcrawl scrape URL -f links               # all links (from the markdown)
fcrawl scrape URL -i ".main" -e ".ads"   # CSS include / exclude
fcrawl scrape g:ab12cd --save-temp       # a [goto] result from `fcrawl search`
```

| Option | Meaning |
|---|---|
| `-f, --format` | `markdown` (default), `html`, `links`, `screenshot`; repeatable |
| `--save-temp` | write to `/tmp/fcrawl-saved/` (Windows: `%TEMP%\fcrawl-saved\`) and print only the path |
| `--article` / `--raw` | aggressive filtering / no filtering |
| `--no-links` | `[text](url)` → `text` |
| `--wait MS`, `--timeout S` | wait before capture; hard timeout (default 12 s) |
| `--screenshot-full` | full-page screenshot |
| `--no-jina` | never fall back to Jina Reader |

About 1 Firecrawl credit per page (PDFs are charged per page). Firecrawl goes first; Jina Reader is tried only if Firecrawl fails or returns a blocked page. Both results must pass the same check: challenge pages, HTTP errors and empty pages are failures (`status=blocked`) and are never cached.

## search — Google via Serper

```bash
fcrawl search "query"
fcrawl search "query" -l 20              # each extra page = 1 more credit
fcrawl search "query" -L zh-TW --location "Taipei, Taiwan"
fcrawl search "query" --since 2w         # or --tbs qdr:w
fcrawl search "query" --news
fcrawl search "site:github.com query"
fcrawl search "query" --urls-only
```

Chinese queries automatically get Taiwan results (`gl=tw`, `hl=zh-tw`). Gateway-only options:

- `--engine firecrawl`: Firecrawl's search instead (2 Firecrawl credits per 10 results, real URLs).
- `--single` / `--batches N`: control how many identical Serper searches are merged.
- `--resolve`: resolve every `[goto]` ticket after the search.
- `--debug`: show provider, timing and batch mode.

**Goto tickets.** Google sometimes replaces result links with signed `google.com/goto` tickets. fcrawl prints these as `[goto] <breadcrumb>` with a `→ fcrawl scrape g:xxxxxx` line. Scrape the `g:` id directly: fcrawl resolves it while scraping.

## places

```bash
fcrawl places "拉麵" --near "台中車站"
fcrawl places "耳鼻喉科" --near 24.137,120.687 --open-now --json
fcrawl places "cafe" --near - --radius-m 1500 --sort rating -l 3  # read one line from stdin
fcrawl places "拉麵"                         # this computer, after setup location
```

Requires a token enabled for places. Uses only `~/.fcrawlrc` with `api_url` set to `https://fcrawl.arthurlin.dev`, not project or environment overrides. No web-search fallback, caching, automatic retries or pagination. One page costs **3 Serper credits**, including an empty page. `--near` never asks for device location. Resolving a landmark/address costs **another 3**: an unambiguous match continues automatically (6 total). Otherwise select at the prompt, or in JSON/pipes use `choose_anchor` and pass the chosen candidate's `lat,lng` to `--near` without paying for another lookup. A street address may not match; use a map pin instead of guessing.

Search is Taiwan-first. A translated landmark name can match a different country even with only one result; overseas candidates require confirmation. If the wrong city is offered, include the city in the name or use coordinates.

`--sort distance` (default) or `rating`, `--radius-m` and `-l/--limit` (1–20, default 5) apply to **one page**, not every place in the area. Distances are straight-line, not travel times. `--open-now` filters by regular Taiwan hours, not holiday changes or appointment availability. Unknown schedules and upcoming openings are separate. Each directions link sends the destination to Google Maps when opened; the opening device chooses the starting point.

`--json` never prompts for a candidate. stdout is one object (`status`: `ok`, `empty`, `choose_anchor`, or `error`), notes and credits go to stderr. On failure check `code` and `creditsUsed`; `null` means billing is uncertain, `knownCreditsUsed` covers completed steps. Don't automatically retry. `estimated` marks estimated charges.

### Optional Mac location

```bash
fcrawl setup location                # on the Mac in front of you, opt in once
fcrawl setup location --doctor       # verify installation, no fix
fcrawl whereami                      # time and accuracy (or "fixed"), no gateway request
fcrawl setup location --update       # only to replace the signed helper
fcrawl setup location --uninstall
```

Requires Swift tools and an Apple Development signing identity; normal CLI upgrades don't rebuild the helper. Allow Location Services when prompted. If denied, check System Settings → Privacy & Security → Location Services. Use `--near` for remote sessions, other computers, or if the fix is unreliable. Once enabled, programs running as you can invoke the helper. `whereami --exact` reveals coordinates in terminal history/transcripts; use only deliberately.

Exact Mac coordinates stay on the client for distance calculations. The family gateway and Serper receive search words, any landmark/address you type and the search centre rounded to three decimal places (roughly a 100 m grid, **not anonymous**). Use a public landmark. Even with no places cache, results, directions, terminal history, agent transcripts and upstream logs can reveal your location.

### Fixed position (a computer that never moves)

```bash
fcrawl setup location --fixed 24.137,120.687   # desktop or server, any OS; asks once
echo "24.137,120.687" | fcrawl setup location --fixed - --yes   # keep it out of shell history
fcrawl whereami                                # says "fixed", no coordinates
fcrawl setup location --clear-fixed
```

For a desktop, a home server, or any computer without Mac location: type its coordinates once and `places` without `--near` uses them. Get them from a map pin (in Google Maps, right-click the spot and copy the numbers). Not for a laptop: the position is never refreshed, so it is wrong the moment the computer moves, and it must be set again after moving house.

The coordinates are stored only in `~/.fcrawl-location-fixed.json` (readable by you alone) and take priority over a Mac fix on the same computer. Everything else is the same as Mac location: the exact position stays on the client, searches send the centre rounded to three decimals, and any program running as you can use it. `--doctor` and `whereami` report that a fixed position is set without printing it; `whereami --exact` prints it.

## resolve — goto ticket to real URL

```bash
fcrawl resolve g:ab12cd g:ef34gh [--wait] [--json]
```

Only needed when you want the URL without reading the page. Gateway mode only.

## reddit — public Reddit JSON

```bash
fcrawl reddit post URL_OR_ID [--sort top] [-l 0] [-d 5] [--no-comments] [--json]
fcrawl reddit search "query" [-s subreddit] [-u author] [--sort top -t month] [-l 50]
fcrawl reddit subreddit python [--sort top -t week] [--about]
fcrawl reddit user NAME [--posts-only | --comments-only] [--about]
```

`-l 0` on `post` means all top-level comments. `--after CURSOR` pages through listings. If Reddit blocks the JSON endpoints, fcrawl falls back to the Arctic Shift archive and to Google (`site:reddit.com`) for search.

## x — X / Twitter

```bash
fcrawl x search "query" [--sort top|latest|photos|videos] [-l 50]
fcrawl x tweet URL_OR_ID [--thread] [--with-replies] [--reply-limit 30]
fcrawl x article URL_OR_ID [--raw]       # long-form X articles
fcrawl x user HANDLE
fcrawl x tweets HANDLE [-l 50]
fcrawl x diagnose                        # preflight checks, structured report
```

`--provider` chooses the backend: `gateway` (default in gateway mode), `twscrape` (your own X accounts, the default otherwise), or `twitterapi` (twitterapi.io key). `x accounts add-tokens --ct0 … --auth …`, `add`, `login` and `reset` manage your own accounts in `~/.config/fcrawl/x_accounts.db`. That is direct mode only.

## yt-transcript, yt-channel, yt-search — YouTube

```bash
fcrawl yt-transcript URL [-l zh-Hant] [--list-langs]
fcrawl yt-transcript URL --cookies-from-browser chrome   # when YouTube throttles (429)
fcrawl yt-channel "@handle" [-n 50] [-s views] [-q keyword] [-t shorts] [--with-dates] [--ids-only]
fcrawl yt-search "query" [-n 20] [-s date] [--ids-only]
```

Transcript language order: `-l` choice, then the video's own language, then English, then the first available. Cookies can also be set in `~/.fcrawlrc` (`yt_cookies_from_browser`, `yt_cookies_file`) or with `FCRAWL_YT_COOKIES_*` env vars. By default fcrawl retries with cookies when YouTube blocks (`--no-cookies-on-fail` turns that off).

## yt-transcribe — videos without captions (ElevenLabs, paid)

Gateway mode only, and only for tokens Arthur has enabled. ElevenLabs Scribe v3 fetches the video itself
(the gateway sends `https://www.youtube.com/watch?v=ID`, built from the id); about US$0.20 per hour of video.

```bash
fcrawl yt-transcribe URL [-l zh] [--speakers N] [--no-diarize] [--no-events] [--clean] [--even-if-captions] [--no-cache]
fcrawl yt-transcribe URL --confirm QUOTE_ID [--max-usd 0.10]
fcrawl yt-transcribe --job QUOTE_ID
# output: markdown (default), --plain, --srt, --json; -o FILE; --raw-json FILE; --simplified
```

1. **Quote** (free): the gateway checks that the video really has no captions (manual or automatic), is not live,
   private or age-restricted and is at most 3 hours, and prices it from YouTube's length. You get a quote id that
   works once, for 10 minutes, only for your token and that video. Exit code 3, plus a
   `RESULT status=quote quote_id=… seconds=… usd=… max_usd=…` line. The printed confirm command carries the
   exact maximum (`--max-usd 0.059889`, six decimals); send it back unchanged. Shown prices are rounded up.
2. **Confirm** (paid): reserves up to `max_seconds` from your daily transcription budget, then waits for the
   transcript (Ctrl-C is safe; `--job` waits again without paying again). You are charged the length ElevenLabs
   reports, never more than the quote's maximum.

A transcript anyone already paid for (same video and options) is returned free by the quote call. `--no-cache`
pays for a fresh one. Chinese is converted to Traditional with OpenCC `s2tw` (`程序` stays `程序`); `--simplified`
keeps Scribe's output. Repeated sound tags are merged (`[嘆氣 ×341]`).

Failures: `transcription_in_progress` (the same video is being transcribed right now; later,
`--confirm QUOTE_ID --max-usd 0` picks up that transcript only if it is cached, and is otherwise refused without spending:
if their job failed or the cache was cleared, a plain confirm pays again), `transcribe_paused` / `dispatch_quota` (stop), `video_unfetchable` (ElevenLabs could not download it, free; often temporary), `captions_available`
(use `yt-transcript`), `personal_quota` (resets at Taipei midnight). A timeout or provider error after the job was
sent is charged its reservation and marked `estimated`; don't retry those automatically.

`fcrawl yt-transcript` prints a tip with the estimated price when a video has no captions.

## dcard — Dcard (Taiwan forum)

Dcard pages sit behind Cloudflare, so fcrawl reads Dcard's own JSON API through Firecrawl.

```bash
fcrawl dcard search "query" [-f forum] [--sort relevance|latest|trending|interaction] [--since 90] [-l 0]
fcrawl dcard topic NAME [--hot]
fcrawl dcard forum ALIAS [--popular] [--info]
fcrawl dcard forums [-s keyword] [--school]
fcrawl dcard post ID_OR_URL [ID ...] [--sort oldest|newest|likes] [--replies N|auto|auto:N] [-l 0] [-o dir/]
```

Costs: search/topic 1 credit per 30 posts, forum 1 per 100 posts, a post 1 credit plus 1 per 30 comments. List commands share `--compact` (one line per post), `--min-likes N` and `--by-likes`. Every command prints `credits: N` on stderr at the end. `--sort interaction` finds the long, well-liked experience posts. `--replies auto` expands the most-liked reply threads.

## dev — Firecrawl Developer Index

```bash
fcrawl dev "error message or question"
fcrawl dev "error" -t issue -t pull_request    # types: doc, issue, pull_request, readme
fcrawl dev "retry on 429" -r owner/repo -p 3   # one repo, 3 passages per result
fcrawl dev "config" --source DOC_SOURCE_ID
```

Searches GitHub issues, merged PRs, READMEs and curated docs, and returns the matching passage. Repo filters (`--language`, `--topic`, `--license`, `--min-stars`, `--max-stars`) drop doc results. `dev` always calls Firecrawl Cloud directly, not the gateway. It works without a key at a small daily per-IP limit, and with a Firecrawl `api_key` it uses that key (2 credits per 10 results).

## papers — academic papers (Google Scholar + Firecrawl Research Index)

```bash
fcrawl papers "query"                              # both engines, merged and deduped (= papers search)
fcrawl papers "query" --engine scholar|index|all   # one engine only
fcrawl papers "query" --since 2024 [--until 2025]  # year or YYYY-MM-DD
fcrawl papers "query" --authors Vaswani --category cs.LG   # Research Index filters
fcrawl papers "query" --sort citations|date -l 20 --abstracts --json
fcrawl papers show ID                              # metadata + full abstract (OpenAlex for DOIs the index lacks)
fcrawl papers read ID -q "question" [-k 4]         # full-text passages that answer the question
fcrawl papers related ID [--mode similar|citers|references] [--intent "..."]
fcrawl papers pdf ID [--no-scholar]                # legal free copy, then: fcrawl scrape <url> --save-temp
```

IDs: `arxiv:1706.03762`, `doi:10.1038/...`, `pmid:N`, `pmcid:PMCN`, bare arXiv ids/DOIs, or arxiv.org / doi.org / PubMed / PMC URLs.

- **scholar** is Google Scholar through Serper (gateway: `/gw/search` with `type: "scholar"`; direct mode: `serper_api_key`). It covers every field including IEEE/ACM and gives the year, citation count and often a PDF link. Cost: 1 Serper credit per 10 results, shown as `credits:` on stderr. Google Scholar returns at most 10 per page, and a year filter can return fewer.
- **index** is Firecrawl's Research Index: about 43M abstracts from PubMed, bioRxiv, medRxiv and arXiv. It is free and keyless and called directly (like `dev`), with a Firecrawl `api_key` only raising the rate limit. It gives full abstracts and powers `read`, `related` and `show`. It is weak on engineering venues (IEEE circuits papers are mostly missing), and full-text passages exist mainly for arXiv papers.
- The default `all` runs both in parallel and interleaves them rank by rank. The same paper (same DOI, arXiv or PubMed id, or the same title of 4+ words from both engines) is shown once, with both engines' facts. If one engine fails, the other's results still print, with a warning.
- `--sort citations|date` re-sorts what was found; it does not search for the most-cited papers overall.
- `pdf` only looks at legal open-access sources: arXiv, OpenAlex OA locations (publisher OA pages, PMC and other repositories), Semantic Scholar's open PDF (keyless, often rate limited), and finally the paper's Scholar PDF links (1 Serper credit, skip with `--no-scholar`). Those last links are filtered by host: repositories, OA publishers and university (`.edu`, `.ac.*`) pages are shown, ResearchGate/Academia uploads are shown with a warning, and unknown hosts are hidden. When nothing is found it says so and gives the DOI link. There is no shadow-library support and none is planned. A publisher page behind a login wall scrapes as a normal page; read it and you will see it is abstract only.

## map — discover a site's URLs

```bash
fcrawl map https://docs.example.com [--search api] [--limit 100] [--include-subdomains]
```

## cache

```bash
fcrawl cache stats          # files per command / provider, how many are junk
fcrawl cache clean [--yes]  # list (and with --yes, trash) junk scrape entries
fcrawl cache clear [scrape|search|…]
```

## config

`fcrawl config` prints the active configuration with keys and tokens masked.

## setup claude-code

```bash
fcrawl setup claude-code              # install / update skill + hook + settings + CLAUDE.md section
fcrawl setup claude-code --dry-run
fcrawl setup claude-code --doctor     # check an existing install, run the hook once
fcrawl setup claude-code --uninstall
```

Installs `skills/fcrawl/SKILL.md` and `hooks/fcrawl_gate.py` into `~/.claude` (or `$CLAUDE_CONFIG_DIR`). The hook blocks the built-in WebSearch/WebFetch and blocks `fcrawl` calls from an agent that has not loaded the skill. Run it again after every upgrade.

## transcribe

Local speech-to-text with SenseVoice (Alibaba FunASR). Needs the optional `asr` extra, which pulls in PyTorch, FunASR, pydub and OpenCC (several GB):

```bash
uv tool install --force "fcrawl[asr] @ git+https://github.com/Yan-Yu-Lin/fcrawl.git"
fcrawl transcribe recording.mp3 [-m sensevoice|paraformer|fun-asr-nano] [-f txt|srt|vtt|json] [--simplified]
```

With the extra installed, `yt-transcript` also falls back to local transcription for videos without subtitles (`-t` forces it, `--no-transcribe` disables it). Chinese output is Traditional unless you pass `--simplified`. Runs on Apple Silicon (MPS), CUDA or CPU.
