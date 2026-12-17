# fcrawl

With CLI 0.3 and Gateway v2, gateway-mode runtime requires only `https://fcrawl.arthurlin.dev`. Install still needs GitHub and package access. Reddit, YouTube metadata/captions, developer and paper indexes now run remotely. Use `fcrawl papers pdf ID -o paper.pdf` for supported open PDFs (16 MiB maximum). Direct mode remains available without a gateway token. Local X providers and local (SenseVoice) audio transcription require direct mode; paid ElevenLabs transcription of caption-less YouTube videos (`fcrawl yt-transcribe`) runs on the gateway for enabled tokens. On a full queue the CLI briefly retries only explicit pre-dispatch rejections; exhausted budgets or uncertain charges are not automatically replayed.

fcrawl is a command-line tool that gives AI coding agents (Claude Code and similar) real access to the web: Google search, any page as clean markdown, Reddit threads, X/Twitter, YouTube transcripts, Dcard and GitHub issues/docs.

Why not the agent's built-in WebSearch/WebFetch? Those pass pages through a summariser first, so the agent gets a book report instead of the book. fcrawl hands over the real text, saves big pages to a file the agent reads, and never reports a blocked or empty page as a success.

## Quick start

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and a gateway token from Arthur.

**1. Install**

```bash
uv tool install "git+https://github.com/Yan-Yu-Lin/fcrawl.git"
```

**2. Configure.** Create `~/.fcrawlrc` (on Windows: `C:\Users\<you>\.fcrawlrc`) with:

```json
{
  "api_url": "https://fcrawl.arthurlin.dev",
  "gateway_token": "fgw_..."
}
```

Keep the token private (`chmod 600 ~/.fcrawlrc`). fcrawl refuses to send it over plain `http://` except to home-LAN/tailnet addresses.

**3. Connect Claude Code** (installs the fcrawl skill and a hook that routes web access through fcrawl):

```bash
fcrawl setup claude-code
```

**Upgrade later:** `uv tool install --force "git+https://github.com/Yan-Yu-Lin/fcrawl.git" && fcrawl setup claude-code`.
`fcrawl setup claude-code --doctor` checks the installation.

## What you can do

**Read a page**

```bash
fcrawl scrape URL --save-temp          # full page saved to a temp file; prints its path
fcrawl scrape URL --article --no-links # just the article text
fcrawl scrape URL -f links             # every link on the page
```

**Search Google**

```bash
fcrawl search "query"                  # ~10 results (one Google page)
fcrawl search "query" -L zh-TW         # Taiwan / Traditional Chinese results
fcrawl search "query" --since 7d       # only recent results; --news for news
```

Sometimes Google hides a result's real address behind a ticket. fcrawl then shows `[goto] <site breadcrumb>` with a short id like `g:ab12cd`. To read it, run `fcrawl scrape g:ab12cd --save-temp` and fcrawl resolves the address itself.

**Nearby places** (enabled gateway tokens only, no cache)

```bash
fcrawl places "拉麵" --near "台中車站"       # up to 6 Serper credits
fcrawl places "診所" --near 24.137,120.687 --open-now --json  # 3 credits
```

Use a public landmark or coordinates on any platform. To omit `--near`, opt in once: `fcrawl setup location` on a Mac with an Apple Development identity (one fix per search), or `fcrawl setup location --fixed LAT,LNG` on a computer that never moves (any OS). The gateway and Serper receive your search words and approximate location. [Privacy, operating hours and directions](docs/commands.md#places).

**Reddit**

```bash
fcrawl reddit post URL --json          # post + comment tree
fcrawl reddit search "query" -s python # search (optionally in one subreddit)
```

**X / Twitter**

```bash
fcrawl x search "query" --sort latest
fcrawl x tweet URL --thread            # add --with-replies for the discussion
fcrawl x user handle                   # profile; `x tweets handle` for timeline
```

**YouTube**

```bash
fcrawl yt-transcript URL               # transcript (-l zh-Hant for a language)
fcrawl yt-channel "@handle" --sort views
fcrawl yt-search "query"
fcrawl yt-transcribe URL               # no captions at all: price quote (ElevenLabs, paid, enabled tokens only)
fcrawl yt-transcribe URL --confirm tq_…   # after the user agrees: transcribe
```

**Dcard** (new)

```bash
fcrawl dcard search "query" --sort interaction
fcrawl dcard post ID --sort likes      # full post + comments
fcrawl dcard forum military --compact  # latest posts in a forum
```

**Code and docs search** (new: GitHub issues, PRs, READMEs and curated docs, with the matching passage)

```bash
fcrawl dev "error message"
fcrawl dev "error message" -t issue -t pull_request
```

**Academic papers** (new: Google Scholar + Firecrawl's Research Index, merged)

```bash
fcrawl papers "query"                  # titles, year, citations, abstract, PDF link
fcrawl papers read arxiv:ID -q "..."   # the passages of one paper that answer a question
fcrawl papers pdf doi:...              # a legal free copy, if one exists
```

More: `map`, `resolve`, `cache`, `config`, `x diagnose`, and every flag, in [docs/commands.md](docs/commands.md). Any command also takes `--help`.

## How it works

- **Gateway mode** (the setup above): fcrawl sends each request to the family gateway, which holds the real Firecrawl, Serper and X credentials, shares them fairly between people and caches results. Your machine holds only the token.
- **Checked results:** pages are fetched with Firecrawl, falling back to Jina Reader. Challenge pages, error pages and empty pages count as failures. They are reported as `status=blocked` and never cached.
- **Cache:** results are cached for 7 days in the temp folder (`/tmp/fcrawl-cache`, `%TEMP%` on Windows). `--no-cache` forces a fresh fetch.
- **Windows** works. Claude Code runs fcrawl through Git Bash, and output is UTF-8.

## Using your own keys (direct mode)

Without a gateway, fcrawl can call Firecrawl, Serper and X directly with your own keys, including a pool of several Firecrawl accounts. See [docs/direct-mode.md](docs/direct-mode.md).

## Optional: local transcription

`fcrawl transcribe FILE` and the `yt-transcript` fallback for videos without subtitles run SenseVoice speech recognition on your own machine. It is an optional extra (PyTorch + FunASR, several GB) and is not installed by default. Details in [docs/commands.md](docs/commands.md#transcribe).

## Development

```bash
git clone https://github.com/Yan-Yu-Lin/fcrawl.git && cd fcrawl
uv sync
uv run fcrawl --help
uv run --with pytest python -m pytest -q
```

Layout and project rules for contributors (human or AI) are in [CLAUDE.md](CLAUDE.md).

© Yan-Yu Lin. All rights reserved.
