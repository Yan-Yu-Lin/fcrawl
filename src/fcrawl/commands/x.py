"""X/Twitter commands for fcrawl"""

import asyncio
import json
import re
from contextlib import aclosing
from typing import Optional

import click
from rich.console import Console
from ..utils.output import Progress, SpinnerColumn, TextColumn
from rich.table import Table

from twscrape import NoAccountError, Tweet, User
from twscrape.models import parse_tweet

from ..utils.article_parser import parse_article_from_response
from ..utils.config import is_gateway
from ..utils.output import save_to_file
from ..utils.x_client import get_x_api, get_x_db_path, get_x_pool
from ._x_diagnose import render_diagnostics, run_diagnostics
from . import _x_gateway as gateway_backend
from . import _x_twitterapi as twitterapi_backend

console = Console()

# Choices shared by every x subcommand that supports backend switching.
# 'twscrape' (local cookies) stays the default, unless .fcrawlrc has a
# gateway_token: then the family gateway holds the cookies and is the default.
PROVIDER_CHOICES = ['twscrape', 'twitterapi', 'gateway']
def _provider(ctx, param, value):
    if is_gateway() and value not in (None, 'gateway'):
        raise click.UsageError("Gateway mode requires --provider gateway")
    return value or ('gateway' if is_gateway() else 'twscrape')


def _format_unlock(dt) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "unknown"


def _handle_no_account_error(e: NoAccountError) -> None:
    if e.cause == "no_accounts_added":
        console.print("[red]No X accounts configured.[/red]")
        console.print("Run: [bold]fcrawl x accounts add <file>[/bold]")
        console.print("Or:  [bold]fcrawl x accounts add-tokens --ct0 VALUE --auth VALUE[/bold]")
        return

    if e.cause == "all_rate_limited":
        console.print("[yellow]All X accounts are rate limited for this queue.[/yellow]")
        console.print(f"Queue: [bold]{e.queue}[/bold]")
        console.print(f"Next unlock: [bold]{_format_unlock(e.next_unlock_at)}[/bold]")
        console.print("Run [bold]fcrawl x accounts[/bold] to inspect account locks.")
        return

    if e.cause == "all_unknown_errors":
        console.print("[red]All X accounts are locked after unknown HTTP errors.[/red]")
        console.print("This often means X changed an upstream API or x-client-transaction-id format.")
        console.print("Run [bold]fcrawl x diagnose[/bold] to see the actual HTTP status/body.")
        return

    if e.cause == "all_banned":
        console.print("[red]No active X accounts are available.[/red]")
        console.print("All configured accounts are inactive after auth or access-control errors.")
        console.print("Run [bold]fcrawl x accounts[/bold] to inspect the stored error details.")
        return

    console.print(f"[red]{e}[/red]")
    console.print("Run [bold]fcrawl x diagnose[/bold] for a structured backend check.")


def extract_tweet_id(id_or_url: str) -> int:
    """Extract tweet ID from URL or return the ID directly."""
    # Handle URLs like https://x.com/user/status/123456789 or https://twitter.com/user/status/123456789
    match = re.search(r'/status/(\d+)', id_or_url)
    if match:
        return int(match.group(1))
    # Assume it's a direct ID
    return int(id_or_url)


def format_number(n: int | None) -> str:
    """Format a number with commas for readability."""
    if n is None:
        return "0"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return f"{n:,}"


def _media_summary(media) -> str | None:
    """Return a short summary line for tweet media, or None if no media."""
    if not media:
        return None
    bits = []
    if media.photos:
        bits.append(f"{len(media.photos)} photo{'s' if len(media.photos) != 1 else ''}")
    if media.videos:
        bits.append(f"{len(media.videos)} video{'s' if len(media.videos) != 1 else ''}")
    if media.animated:
        bits.append(f"{len(media.animated)} gif{'s' if len(media.animated) != 1 else ''}")
    return ", ".join(bits) if bits else None


def display_tweet(tweet: Tweet, indent: str = ""):
    """Display a tweet in a formatted way.

    Args:
        tweet: The tweet to render.
        indent: Prefix applied to every line. Used for nesting quoted tweets.
    """
    console.print(f"{indent}" + "=" * 60)
    console.print(f"{indent}[bold cyan]@{tweet.user.username}[/bold cyan] ({tweet.user.displayname})")
    console.print(f"{indent}[dim]Followers: {format_number(tweet.user.followersCount)} | {tweet.date.strftime('%Y-%m-%d %H:%M:%S')}[/dim]")
    console.print(f"{indent}[blue]{tweet.url}[/blue]")

    # Reply context (when tweet is a reply to someone else)
    if tweet.inReplyToUser is not None:
        console.print(f"{indent}[dim]↳ replying to @{tweet.inReplyToUser.username}[/dim]")

    console.print()
    # rawContent can be multiline; prefix each line with indent for clean nesting
    for line in tweet.rawContent.splitlines() or [""]:
        console.print(f"{indent}{line}")

    # Media summary
    media_line = _media_summary(tweet.media)
    if media_line:
        console.print(f"{indent}[dim]📎 {media_line}[/dim]")

    # Quoted tweet (recursive, nested with extra indent)
    if tweet.quotedTweet is not None:
        console.print()
        console.print(f"{indent}[yellow]┌─ Quoting ─────[/yellow]")
        display_tweet(tweet.quotedTweet, indent=indent + "[yellow]│[/yellow] ")
        console.print(f"{indent}[yellow]└───────────────[/yellow]")

    # Retweet indicator (retweets wrap the full original; we already rendered the
    # outer tweet's metadata, so just point at the underlying original)
    if tweet.retweetedTweet is not None:
        console.print(f"{indent}[green]🔁 Retweet of {tweet.retweetedTweet.url}[/green]")

    console.print()

    # Engagement stats
    stats = []
    stats.append(f"[red]<3[/red] {format_number(tweet.likeCount)}")
    stats.append(f"[green]RT[/green] {format_number(tweet.retweetCount)}")
    stats.append(f"[blue]Reply[/blue] {format_number(tweet.replyCount)}")
    if tweet.quoteCount:
        stats.append(f"[yellow]Quote[/yellow] {format_number(tweet.quoteCount)}")
    if tweet.viewCount:
        stats.append(f"[dim]Views[/dim] {format_number(tweet.viewCount)}")
    console.print(f"{indent}" + "  ".join(stats))


def display_article(article):
    """Display article content in markdown format."""
    console.print()
    console.print("─" * 60)
    console.print(f"[bold magenta]📄 Article: {article.title}[/bold magenta]")
    console.print("─" * 60)
    console.print()
    console.print(article.to_markdown())
    console.print()
    if article.cover_image_url:
        console.print(f"[dim]Cover image: {article.cover_image_url}[/dim]")


def display_user(user: User):
    """Display a user profile in a formatted way."""
    console.print("=" * 60)
    console.print(f"[bold cyan]@{user.username}[/bold cyan] ({user.displayname})")
    if user.blue:
        console.print("[blue]Verified[/blue]")
    console.print(f"[blue]{user.url}[/blue]")
    console.print()
    if user.rawDescription:
        console.print(user.rawDescription)
        console.print()
    if user.location:
        console.print(f"[dim]Location:[/dim] {user.location}")
    console.print(f"[dim]Joined:[/dim] {user.created.strftime('%Y-%m-%d')}")
    console.print()
    console.print(f"[bold]Followers:[/bold] {format_number(user.followersCount)}  [bold]Following:[/bold] {format_number(user.friendsCount)}")
    console.print(f"[bold]Tweets:[/bold] {format_number(user.statusesCount)}  [bold]Likes:[/bold] {format_number(user.favouritesCount)}")


def _media_to_dict(media) -> dict:
    """Serialize Media to a simple dict. Empty if no media on the tweet."""
    if not media:
        return {}
    out: dict = {}
    if media.photos:
        out["photos"] = [p.url for p in media.photos]
    if media.videos:
        videos = []
        for v in media.videos:
            # Pick the highest-bitrate mp4 variant as the canonical URL
            mp4_variants = [
                var for var in v.variants if var.contentType == "video/mp4"
            ]
            best = max(mp4_variants, key=lambda x: x.bitrate, default=None)
            videos.append({
                "thumbnail": v.thumbnailUrl,
                "url": best.url if best else None,
                "duration_ms": v.duration,
            })
        out["videos"] = videos
    if media.animated:
        out["gifs"] = [
            {"thumbnail": g.thumbnailUrl, "url": g.videoUrl}
            for g in media.animated
        ]
    return out


def tweet_to_dict(tweet: Tweet) -> dict:
    """Convert a Tweet to a dictionary for JSON output.

    Recursively serializes quotedTweet and retweetedTweet so the full
    relational structure of a tweet is preserved (quotes, replies, media).
    """
    d: dict = {
        "id": tweet.id,
        "url": tweet.url,
        "date": tweet.date.isoformat(),
        "lang": tweet.lang,
        "user": {
            "username": tweet.user.username,
            "displayname": tweet.user.displayname,
            "followersCount": tweet.user.followersCount,
        },
        "content": tweet.rawContent,
        "likeCount": tweet.likeCount,
        "retweetCount": tweet.retweetCount,
        "replyCount": tweet.replyCount,
        "quoteCount": tweet.quoteCount,
        "bookmarkedCount": tweet.bookmarkedCount,
        "viewCount": tweet.viewCount,
        "hashtags": tweet.hashtags,
    }

    media = _media_to_dict(tweet.media)
    if media:
        d["media"] = media

    if tweet.inReplyToUser is not None:
        d["inReplyTo"] = {
            "username": tweet.inReplyToUser.username,
            "tweetId": tweet.inReplyToTweetIdStr,
        }

    if tweet.quotedTweet is not None:
        d["quotedTweet"] = tweet_to_dict(tweet.quotedTweet)

    if tweet.retweetedTweet is not None:
        d["retweetedTweet"] = tweet_to_dict(tweet.retweetedTweet)

    return d


def user_to_dict(user: User) -> dict:
    """Convert a User to a dictionary for JSON output."""
    return {
        "id": user.id,
        "username": user.username,
        "displayname": user.displayname,
        "url": user.url,
        "description": user.rawDescription,
        "location": user.location,
        "created": user.created.isoformat(),
        "followersCount": user.followersCount,
        "friendsCount": user.friendsCount,
        "statusesCount": user.statusesCount,
        "favouritesCount": user.favouritesCount,
        "verified": user.verified,
        "blue": user.blue,
    }


@click.group()
def x():
    """X/Twitter commands - search, fetch tweets, and manage accounts.

    \b
    Examples:
        fcrawl x search "Claude Code" --limit 10
        fcrawl x tweet https://x.com/user/status/123
        fcrawl x user elonmusk
        fcrawl x tweets anthropic --limit 20
        fcrawl x accounts
    """
    if is_gateway() and click.get_current_context().invoked_subcommand in ("diagnose", "accounts"):
        raise click.UsageError("Local X account operations require direct mode")


@x.command(name='diagnose')
def x_diagnose():
    """Run twscrape/X preflight checks and print a structured report."""
    try:
        report = asyncio.run(run_diagnostics())
    except Exception as e:
        console.print(f"[red]Error running diagnostics: {e}[/red]")
        raise click.Abort()

    render_diagnostics(report, console)
    if not report["ok"]:
        raise click.ClickException(report["summary"])


@x.command(name='search')
@click.argument('query')
@click.option('--limit', '-l', type=int, default=20, help='Maximum number of results')
@click.option('--sort', type=click.Choice(['top', 'latest', 'photos', 'videos']), default='top',
              help='Sort order (default: top)')
@click.option('--provider', type=click.Choice(PROVIDER_CHOICES), callback=_provider,
              help='Backend: twscrape (local cookies), twitterapi (paid), gateway (family gateway; default when gateway_token is set).')
@click.option('-o', '--output', help='Save output to file')
@click.option('--json', 'json_output', is_flag=True, help='Output as JSON')
def x_search(query: str, limit: int, sort: str, provider: str, output: Optional[str], json_output: bool):
    """Search for tweets on X/Twitter.

    \b
    Examples:
        fcrawl x search "Claude Code"
        fcrawl x search "AI news" --limit 50 --sort top
        fcrawl x search "python" -o results.json --json
        fcrawl x search "claude code" --provider twitterapi
    """
    # twitterapi backend: short-circuit to the helper module. The twitterapi
    # backend does its own API-key check + error translation; sort option is
    # mapped inside fetch_search() so we don't need product mapping here.
    if provider in ('twitterapi', 'gateway'):
        backend = twitterapi_backend if provider == 'twitterapi' else gateway_backend
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console
        ) as progress:
            progress.add_task(f"Searching for '{query}' ({provider})...", total=None)
            tweets = backend.fetch_search(query, limit=limit, sort=sort)
            progress.stop()

        if not tweets:
            console.print("[yellow]No tweets found[/yellow]")
            return

        console.print(f"[green]Found {len(tweets)} tweets[/green]")

        if json_output or output:
            data = [tweet_to_dict(t) for t in tweets]
            if output:
                save_to_file(json.dumps(data, indent=2), output, 'json')
            if json_output and not output:
                console.print_json(json.dumps(data, indent=2))
        else:
            for tweet in tweets:
                display_tweet(tweet)
            console.print("=" * 60)
        return

    # twscrape backend (original path) -----------------------------------
    # Map sort options to X API product values
    sort_map = {
        'top': 'Top',
        'latest': 'Latest',
        'photos': 'Photos',
        'videos': 'Videos',
    }
    product = sort_map.get(sort, 'Latest')

    async def _fetch():
        api = get_x_api()
        results = []
        async with aclosing(api.search(query, limit=limit, kv={'product': product})) as gen:
            async for tweet in gen:
                results.append(tweet)
                if len(results) >= limit:
                    break
        return results

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task = progress.add_task(f"Searching for '{query}'...", total=None)

        try:
            tweets = asyncio.run(_fetch())
            progress.stop()
        except NoAccountError as e:
            progress.stop()
            _handle_no_account_error(e)
            raise click.Abort()
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    if not tweets:
        console.print("[yellow]No tweets found[/yellow]")
        return

    console.print(f"[green]Found {len(tweets)} tweets[/green]")

    if json_output or output:
        data = [tweet_to_dict(t) for t in tweets]
        if output:
            save_to_file(json.dumps(data, indent=2), output, 'json')
        if json_output and not output:
            console.print_json(json.dumps(data, indent=2))
    else:
        for tweet in tweets:
            display_tweet(tweet)
        console.print("=" * 60)


@x.command(name='tweet')
@click.argument('id_or_url')
@click.option('--thread', is_flag=True, help='Fetch full thread (author replies)')
@click.option('--with-replies', is_flag=True, help='Include replies from other users (use with --thread)')
@click.option('--reply-limit', type=int, default=30, help='Max replies to fetch (default: 30)')
@click.option('--provider', type=click.Choice(PROVIDER_CHOICES), callback=_provider,
              help='Backend: twscrape (local cookies), twitterapi (paid), gateway (family gateway; default when gateway_token is set).')
@click.option('-o', '--output', help='Save output to file')
@click.option('--json', 'json_output', is_flag=True, help='Output as JSON')
def x_tweet(id_or_url: str, thread: bool, with_replies: bool, reply_limit: int, provider: str, output: Optional[str], json_output: bool):
    """Fetch a single tweet by ID or URL.

    \b
    Examples:
        fcrawl x tweet 1234567890
        fcrawl x tweet https://x.com/user/status/1234567890
        fcrawl x tweet 1234567890 --thread  # Fetch full thread
        fcrawl x tweet 1234567890 --thread --with-replies  # Thread + other replies
        fcrawl x tweet 1234567890 --provider twitterapi
    """
    try:
        tweet_id = extract_tweet_id(id_or_url)
    except ValueError:
        console.print(f"[red]Invalid tweet ID or URL: {id_or_url}[/red]")
        raise click.Abort()

    # twitterapi backend: short-circuit to the helper module and return. The
    # twitterapi path doesn't support the article-parsing that twscrape does,
    # so we omit that block when using this provider.
    if provider in ('twitterapi', 'gateway'):
        # Validate flag combo (same rule as twscrape path).
        if with_replies and not thread:
            console.print("[yellow]--with-replies requires --thread flag[/yellow]")
            with_replies = False

        article = None
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console
        ) as progress:
            desc = (
                f"Fetching thread + replies {tweet_id} ({provider})..."
                if with_replies
                else f"Fetching thread {tweet_id} ({provider})..."
                if thread
                else f"Fetching tweet {tweet_id} ({provider})..."
            )
            progress.add_task(desc, total=None)

            if thread:
                if provider == 'gateway':
                    tweets, replies, article = gateway_backend.fetch_thread_and_replies(
                        tweet_id, with_replies=with_replies, reply_limit=reply_limit
                    )
                else:
                    tweets, replies = twitterapi_backend.fetch_thread_and_replies(
                        tweet_id, with_replies=with_replies, reply_limit=reply_limit
                    )
                if not tweets:
                    progress.stop()
                    console.print(f"[yellow]Tweet {tweet_id} not found[/yellow]")
                    return
            else:
                if provider == 'gateway':
                    single, article = gateway_backend.fetch_tweet(tweet_id)
                else:
                    single = twitterapi_backend.fetch_tweet(tweet_id)
                if not single:
                    progress.stop()
                    console.print(f"[yellow]Tweet {tweet_id} not found[/yellow]")
                    return
                tweets = [single]
                replies = []

            progress.stop()
            if thread:
                msg = f"[green]Found {len(tweets)} tweets in thread[/green]"
                if replies:
                    msg += f" [dim]+ {len(replies)} replies[/dim]"
                console.print(msg)

        if json_output or output:
            if thread and with_replies:
                data = {
                    "thread": [tweet_to_dict(t) for t in tweets],
                    "replies": [tweet_to_dict(t) for t in replies],
                }
                if article:
                    data["article"] = article.to_dict()
            elif thread:
                data = [tweet_to_dict(t) for t in tweets]
                if article:
                    data = {"thread": data, "article": article.to_dict()}
            else:
                data = tweet_to_dict(tweets[0])
                if article:
                    data = {"tweet": data, "article": article.to_dict()}
            if output:
                save_to_file(json.dumps(data, indent=2), output, 'json')
            if json_output and not output:
                console.print_json(json.dumps(data, indent=2))
        else:
            for t in tweets:
                display_tweet(t)
            if thread and len(tweets) > 1:
                console.print(
                    f"\n[dim]Thread: {len(tweets)} tweets from @{tweets[0].user.username}[/dim]"
                )
            if article:
                display_article(article)
            if replies:
                console.print("\n" + "─" * 60)
                console.print(
                    f"[bold]Replies[/bold] [dim]({len(replies)} sorted by likes)[/dim]"
                )
                console.print("─" * 60)
                for t in replies:
                    display_tweet(t)
        return

    # twscrape backend (original path below) -----------------------------

    async def _fetch():
        api = get_x_api()
        # Use raw to get both tweet and article data
        rep = await api.tweet_details_raw(tweet_id)
        if not rep:
            return None, None
        response_json = rep.json()
        tweet = parse_tweet(rep, tweet_id)
        article = parse_article_from_response(response_json)
        return tweet, article

    def _is_reply_to_others(tweet, author_username: str) -> bool:
        """Check if tweet is an @reply to someone other than self."""
        content = tweet.rawContent.strip()
        # If starts with @mention that isn't the author, it's a reply to others
        if content.startswith('@'):
            # Extract the first @mention
            import re
            match = re.match(r'@(\w+)', content)
            if match:
                mentioned = match.group(1).lower()
                # If mentioning someone other than self, it's a reply to others
                if mentioned != author_username.lower():
                    return True
        return False

    async def _fetch_thread(original_tweet, with_replies: bool = False, reply_limit: int = 30):
        """Fetch full thread by walking the inReplyToTweetId chain + fetching replies."""
        api = get_x_api()
        author_id = original_tweet.user.id
        author_username = original_tweet.user.username
        conv_id = original_tweet.conversationId if hasattr(original_tweet, 'conversationId') else original_tweet.id

        seen_ids = set()
        thread_tweets = {}
        other_replies = {}  # Collect replies from other users

        async def add_tweet(t):
            """Add tweet to thread if it's from the author and not a reply to others."""
            if t.id in seen_ids:
                return
            if t.user.id != author_id:
                return
            if _is_reply_to_others(t, author_username):
                return
            seen_ids.add(t.id)
            thread_tweets[t.id] = t

        async def walk_chain_backwards(start_id):
            """Walk backwards via inReplyToTweetId to find all parent tweets."""
            current_id = start_id
            while current_id and current_id not in seen_ids:
                t = await api.tweet_details(current_id)
                if not t:
                    break
                if t.user.id != author_id:
                    break  # Hit a tweet from another user, stop
                await add_tweet(t)
                current_id = t.inReplyToTweetId

        async def walk_chain_forwards(start_id):
            """Walk forwards by fetching replies and following author's replies."""
            to_check = [start_id]
            checked = set()
            while to_check:
                current_id = to_check.pop(0)
                if current_id in checked:
                    continue
                checked.add(current_id)

                async with aclosing(api.tweet_replies(current_id, limit=50)) as gen:
                    async for reply in gen:
                        if reply.id in seen_ids:
                            continue
                        if reply.user.id == author_id:
                            await add_tweet(reply)
                            to_check.append(reply.id)
                        elif with_replies and len(other_replies) < reply_limit:
                            # Collect replies from other users
                            seen_ids.add(reply.id)
                            other_replies[reply.id] = reply

        # Step 1: Add original tweet
        await add_tweet(original_tweet)

        # Step 2: Get tweets from user timeline with same conversationId
        # Lower limit since old threads won't be found anyway, forwards walking handles it
        async with aclosing(api.user_tweets_and_replies(author_id, limit=50)) as gen:
            async for t in gen:
                if hasattr(t, 'conversationId') and t.conversationId == conv_id:
                    await add_tweet(t)

        # Step 3: Walk backwards from each found tweet to fill gaps
        for tid in list(thread_tweets.keys()):
            t = thread_tweets[tid]
            if t.inReplyToTweetId:
                await walk_chain_backwards(t.inReplyToTweetId)

        # Step 4: Walk forwards from original to find any replies we missed
        # Only do this if we need replies from others, or if timeline didn't find the thread
        if with_replies or len(thread_tweets) <= 1:
            await walk_chain_forwards(original_tweet.id)

        # If we didn't find anything, fall back to just the original
        if not thread_tweets:
            thread_tweets[original_tweet.id] = original_tweet

        # Sort thread by tweet ID (chronological order)
        thread_result = list(thread_tweets.values())
        thread_result.sort(key=lambda t: t.id)

        # Sort other replies by likes (popularity)
        replies_result = list(other_replies.values())
        replies_result.sort(key=lambda t: t.likeCount, reverse=True)

        return thread_result, replies_result

    # Validate: --with-replies requires --thread
    if with_replies and not thread:
        console.print("[yellow]--with-replies requires --thread flag[/yellow]")
        with_replies = False

    replies = []  # Other users' replies
    article = None  # Article if present

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        desc = f"Fetching thread {tweet_id}..." if thread else f"Fetching tweet {tweet_id}..."
        if with_replies:
            desc = f"Fetching thread + replies {tweet_id}..."
        task = progress.add_task(desc, total=None)

        try:
            tweet, article = asyncio.run(_fetch())
            if not tweet:
                progress.stop()
                console.print(f"[yellow]Tweet {tweet_id} not found[/yellow]")
                return

            if thread:
                tweets, replies = asyncio.run(_fetch_thread(tweet, with_replies, reply_limit))
                progress.stop()
                msg = f"[green]Found {len(tweets)} tweets in thread[/green]"
                if replies:
                    msg += f" [dim]+ {len(replies)} replies[/dim]"
                console.print(msg)
            else:
                tweets = [tweet]
                progress.stop()

        except NoAccountError as e:
            progress.stop()
            _handle_no_account_error(e)
            raise click.Abort()
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    if json_output or output:
        if thread and with_replies:
            # Structured output with thread and replies
            data = {
                "thread": [tweet_to_dict(t) for t in tweets],
                "replies": [tweet_to_dict(t) for t in replies],
            }
            if article:
                data["article"] = article.to_dict()
        elif thread:
            data = [tweet_to_dict(t) for t in tweets]
            if article:
                data = {"thread": data, "article": article.to_dict()}
        else:
            data = tweet_to_dict(tweets[0])
            if article:
                data = {"tweet": data, "article": article.to_dict()}
        if output:
            save_to_file(json.dumps(data, indent=2), output, 'json')
        if json_output and not output:
            console.print_json(json.dumps(data, indent=2))
    else:
        # Display thread
        for t in tweets:
            display_tweet(t)
        if thread and len(tweets) > 1:
            console.print(f"\n[dim]Thread: {len(tweets)} tweets from @{tweets[0].user.username}[/dim]")

        # Display article if present
        if article:
            display_article(article)

        # Display replies if any
        if replies:
            console.print("\n" + "─" * 60)
            console.print(f"[bold]Replies[/bold] [dim]({len(replies)} sorted by likes)[/dim]")
            console.print("─" * 60)
            for t in replies:
                display_tweet(t)


def extract_article_tweet_id(id_or_url: str) -> int:
    """Extract tweet ID from tweet URL, article URL, or direct ID.

    Handles:
    - https://x.com/user/status/123456789
    - https://x.com/i/article/123456789
    - 123456789 (direct ID)
    """
    # Handle article URLs like https://x.com/i/article/123456789
    article_match = re.search(r'/i/article/(\d+)', id_or_url)
    if article_match:
        # Article ID - need to find parent tweet
        # For now, return the article ID and handle specially
        return int(article_match.group(1))

    # Handle tweet URLs
    status_match = re.search(r'/status/(\d+)', id_or_url)
    if status_match:
        return int(status_match.group(1))

    # Assume it's a direct ID
    return int(id_or_url)


@x.command(name='article')
@click.argument('id_or_url')
@click.option('-o', '--output', help='Save output to file')
@click.option('--json', 'json_output', is_flag=True, help='Output as JSON')
@click.option('--raw', is_flag=True, help='Output raw Draft.js blocks instead of markdown')
def x_article(id_or_url: str, output: Optional[str], json_output: bool, raw: bool):
    """Fetch an X article by tweet ID/URL.

    \b
    Examples:
        fcrawl x article https://x.com/user/status/123
        fcrawl x article 123456789
        fcrawl x article 123 -o article.md
        fcrawl x article 123 --json
    """
    from ..utils.article_parser import parse_article_from_response

    try:
        tweet_id = extract_article_tweet_id(id_or_url)
    except ValueError:
        console.print(f"[red]Invalid tweet/article ID or URL: {id_or_url}[/red]")
        raise click.Abort()

    async def _fetch():
        api = get_x_api()
        return await api.tweet_details_raw(tweet_id)  # already asks for article content

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task = progress.add_task(f"Fetching article from tweet {tweet_id}...", total=None)

        try:
            if is_gateway():
                _, article = gateway_backend.fetch_tweet(tweet_id)
                response_json = None
            else:
                rep = asyncio.run(_fetch())
                response_json = rep.json() if rep else None
                article = parse_article_from_response(response_json) if response_json else None
            progress.stop()
        except NoAccountError as e:
            progress.stop()
            _handle_no_account_error(e)
            raise click.Abort()
        except click.Abort:
            raise
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    if not is_gateway() and not response_json:
        console.print(f"[yellow]Tweet {tweet_id} not found[/yellow]")
        return

    if not article:
        console.print(f"[yellow]No article found in tweet {tweet_id}[/yellow]")
        return

    console.print(f"[green]Found article: {article.title}[/green]")

    if json_output or output:
        if raw:
            # Output raw blocks
            data = {
                "rest_id": article.rest_id,
                "title": article.title,
                "preview_text": article.preview_text,
                "cover_image_url": article.cover_image_url,
                "content_blocks": article.content_blocks,
            }
        else:
            data = article.to_dict()

        if output:
            if output.endswith('.json') or json_output:
                save_to_file(json.dumps(data, indent=2), output, 'json')
            else:
                # Save as markdown
                save_to_file(article.to_markdown(), output, 'md')
        if json_output and not output:
            console.print_json(json.dumps(data, indent=2))
    else:
        # Display as markdown
        markdown_content = article.to_markdown()
        console.print()
        console.print(markdown_content)
        console.print()
        if article.cover_image_url:
            console.print(f"[dim]Cover image: {article.cover_image_url}[/dim]")


@x.command(name='user')
@click.argument('handle')
@click.option('--provider', type=click.Choice(PROVIDER_CHOICES), callback=_provider,
              help='Backend: twscrape (local cookies), twitterapi (paid), gateway (family gateway; default when gateway_token is set).')
@click.option('-o', '--output', help='Save output to file')
@click.option('--json', 'json_output', is_flag=True, help='Output as JSON')
def x_user(handle: str, provider: str, output: Optional[str], json_output: bool):
    """Fetch a user profile by handle.

    \b
    Examples:
        fcrawl x user elonmusk
        fcrawl x user anthropic --json
        fcrawl x user anthropic --provider twitterapi
    """
    # Remove @ if present
    handle = handle.lstrip('@')

    # twitterapi backend: short-circuit to the helper module.
    if provider in ('twitterapi', 'gateway'):
        backend = twitterapi_backend if provider == 'twitterapi' else gateway_backend
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console
        ) as progress:
            progress.add_task(f"Fetching user @{handle} ({provider})...", total=None)
            user = backend.fetch_user(handle)
            progress.stop()

        if not user:
            console.print(f"[yellow]User @{handle} not found[/yellow]")
            return

        if json_output or output:
            data = user_to_dict(user)
            if output:
                save_to_file(json.dumps(data, indent=2), output, 'json')
            if json_output and not output:
                console.print_json(json.dumps(data, indent=2))
        else:
            display_user(user)
        return

    # twscrape backend (original path) -----------------------------------
    async def _fetch():
        api = get_x_api()
        return await api.user_by_login(handle)

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task = progress.add_task(f"Fetching user @{handle}...", total=None)

        try:
            user = asyncio.run(_fetch())
            progress.stop()
        except NoAccountError as e:
            progress.stop()
            _handle_no_account_error(e)
            raise click.Abort()
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    if not user:
        console.print(f"[yellow]User @{handle} not found[/yellow]")
        return

    if json_output or output:
        data = user_to_dict(user)
        if output:
            save_to_file(json.dumps(data, indent=2), output, 'json')
        if json_output and not output:
            console.print_json(json.dumps(data, indent=2))
    else:
        display_user(user)


@x.command(name='tweets')
@click.argument('handle')
@click.option('--limit', '-l', type=int, default=20, help='Maximum number of tweets')
@click.option('--provider', type=click.Choice(PROVIDER_CHOICES), callback=_provider,
              help='Backend: twscrape (local cookies), twitterapi (paid), gateway (family gateway; default when gateway_token is set).')
@click.option('-o', '--output', help='Save output to file')
@click.option('--json', 'json_output', is_flag=True, help='Output as JSON')
def x_tweets(handle: str, limit: int, provider: str, output: Optional[str], json_output: bool):
    """Fetch tweets from a user's timeline.

    \b
    Examples:
        fcrawl x tweets anthropic
        fcrawl x tweets elonmusk --limit 50
        fcrawl x tweets anthropic --provider twitterapi
    """
    # Remove @ if present
    handle = handle.lstrip('@')

    # twitterapi backend: short-circuit to the helper module.
    if provider in ('twitterapi', 'gateway'):
        backend = twitterapi_backend if provider == 'twitterapi' else gateway_backend
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            console=console
        ) as progress:
            progress.add_task(f"Fetching tweets from @{handle} ({provider})...", total=None)
            user, tweets = backend.fetch_user_tweets(handle, limit=limit)
            progress.stop()

        if user is None:
            console.print(f"[yellow]User @{handle} not found[/yellow]")
            return
        if not tweets:
            console.print(f"[yellow]No tweets found for @{handle}[/yellow]")
            return

        console.print(f"[green]Found {len(tweets)} tweets from @{handle}[/green]")

        if json_output or output:
            data = [tweet_to_dict(t) for t in tweets]
            if output:
                save_to_file(json.dumps(data, indent=2), output, 'json')
            if json_output and not output:
                console.print_json(json.dumps(data, indent=2))
        else:
            for tweet in tweets:
                display_tweet(tweet)
            console.print("=" * 60)
        return

    # twscrape backend (original path) -----------------------------------
    async def _fetch():
        api = get_x_api()
        # First get the user to get their ID
        user = await api.user_by_login(handle)
        if not user:
            return None, []

        results = []
        async with aclosing(api.user_tweets(user.id, limit=limit)) as gen:
            async for tweet in gen:
                results.append(tweet)
                if len(results) >= limit:
                    break
        return user, results

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task = progress.add_task(f"Fetching tweets from @{handle}...", total=None)

        try:
            user, tweets = asyncio.run(_fetch())
            progress.stop()
        except NoAccountError as e:
            progress.stop()
            _handle_no_account_error(e)
            raise click.Abort()
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    if user is None:
        console.print(f"[yellow]User @{handle} not found[/yellow]")
        return

    if not tweets:
        console.print(f"[yellow]No tweets found for @{handle}[/yellow]")
        return

    console.print(f"[green]Found {len(tweets)} tweets from @{handle}[/green]")

    if json_output or output:
        data = [tweet_to_dict(t) for t in tweets]
        if output:
            save_to_file(json.dumps(data, indent=2), output, 'json')
        if json_output and not output:
            console.print_json(json.dumps(data, indent=2))
    else:
        for tweet in tweets:
            display_tweet(tweet)
        console.print("=" * 60)


@x.group(name='accounts', invoke_without_command=True)
@click.pass_context
def x_accounts(ctx):
    """Manage X/Twitter accounts for authentication.

    \b
    Examples:
        fcrawl x accounts              # List all accounts
        fcrawl x accounts add file.txt # Add accounts from file
        fcrawl x accounts reset        # Reset rate limit locks
    """
    if ctx.invoked_subcommand is None:
        # Default behavior: list accounts
        _list_accounts()


def _list_accounts():
    """List all configured accounts."""
    async def _fetch():
        pool = get_x_pool()
        return await pool.accounts_info()

    try:
        accounts = asyncio.run(_fetch())
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise click.Abort()

    if not accounts:
        console.print("[yellow]No accounts configured.[/yellow]")
        console.print("\nTo add accounts, create a file with format:")
        console.print("  username:password:email:email_password")
        console.print("\nThen run: [bold]fcrawl x accounts add <file>[/bold]")
        return

    table = Table(title="X/Twitter Accounts")
    table.add_column("Username", style="cyan")
    table.add_column("Active", style="green")
    table.add_column("Logged In")
    table.add_column("Requests", justify="right")
    table.add_column("Last Used")
    table.add_column("Locks")
    table.add_column("Cause")
    table.add_column("HTTP", justify="right")
    table.add_column("Error", style="red")

    for acc in accounts:
        active = "[green]Yes[/green]" if acc["active"] else "[red]No[/red]"
        logged_in = "[green]Yes[/green]" if acc["logged_in"] else "[dim]No[/dim]"
        last_used = acc["last_used"].strftime("%Y-%m-%d %H:%M") if acc["last_used"] else "-"
        locks = acc.get("locks") or {}
        lock_text = ", ".join(
            f"{queue}: {until.strftime('%m-%d %H:%M')}" for queue, until in locks.items()
        ) if locks else "-"
        error = acc["error_msg"] or acc.get("last_error_body") or "-"
        cause = acc.get("last_error_cause") or "-"
        status = str(acc.get("last_error_status") or "-")

        table.add_row(
            acc["username"],
            active,
            logged_in,
            str(acc["total_req"]),
            last_used,
            lock_text,
            cause,
            status,
            error[:40] + "..." if len(error) > 40 else error,
        )

    console.print(table)
    console.print(f"\n[dim]Database: {get_x_db_path()}[/dim]")


@x_accounts.command(name='add')
@click.argument('file', type=click.Path(exists=True))
@click.option('--format', '-f', 'line_format', default='username:password:email:email_password',
              help='Line format (default: username:password:email:email_password)')
def x_accounts_add(file: str, line_format: str):
    """Add accounts from a file.

    \b
    File format (default): username:password:email:email_password
    One account per line.

    \b
    Examples:
        fcrawl x accounts add accounts.txt
        fcrawl x accounts add accounts.txt --format "username,password,email,email_password"
    """
    async def _add():
        pool = get_x_pool()
        await pool.load_from_file(file, line_format)
        # Try to login
        return await pool.login_all()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task = progress.add_task("Adding and logging in accounts...", total=None)

        try:
            result = asyncio.run(_add())
            progress.stop()
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    console.print(f"[green]Added {result['total']} accounts[/green]")
    console.print(f"  Success: {result['success']}")
    console.print(f"  Failed: {result['failed']}")

    if result['failed'] > 0:
        console.print("\n[yellow]Some accounts failed to login. Run 'fcrawl x accounts' to see details.[/yellow]")


@x_accounts.command(name='reset')
def x_accounts_reset():
    """Reset all rate limit locks on accounts.

    This unlocks accounts that are temporarily locked due to rate limits.
    """
    async def _reset():
        pool = get_x_pool()
        await pool.reset_locks()

    try:
        asyncio.run(_reset())
        console.print("[green]All account locks have been reset.[/green]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise click.Abort()


@x_accounts.command(name='login')
@click.argument('username', required=False)
def x_accounts_login(username: Optional[str]):
    """Login accounts (all inactive or specific username).

    \b
    Examples:
        fcrawl x accounts login           # Login all inactive accounts
        fcrawl x accounts login myuser    # Login specific account
    """
    async def _login():
        pool = get_x_pool()
        if username:
            return await pool.login_all([username])
        else:
            return await pool.login_all()

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        console=console
    ) as progress:
        task = progress.add_task("Logging in accounts...", total=None)

        try:
            result = asyncio.run(_login())
            progress.stop()
        except Exception as e:
            progress.stop()
            console.print(f"[red]Error: {e}[/red]")
            raise click.Abort()

    console.print("[green]Login complete[/green]")
    console.print(f"  Total: {result['total']}")
    console.print(f"  Success: {result['success']}")
    console.print(f"  Failed: {result['failed']}")


@x_accounts.command(name='add-tokens')
@click.option('--ct0', required=True, help='ct0 cookie value from browser')
@click.option('--auth', 'auth_token', required=True, help='auth_token cookie value from browser')
@click.option('--name', 'username', default=None, help='Account name (auto-generated if not provided)')
def x_accounts_add_tokens(ct0: str, auth_token: str, username: Optional[str]):
    """Add account using browser tokens (ct0 + auth_token).

    \b
    Extract ct0 and auth_token cookies from your browser after logging into X/Twitter,
    then use this command to add the account without needing username/password.

    \b
    Examples:
        fcrawl x accounts add-tokens --ct0 "abc123..." --auth "xyz789..."
        fcrawl x accounts add-tokens --ct0 "abc123..." --auth "xyz789..." --name myaccount
    """
    import hashlib

    # Auto-generate username if not provided
    if not username:
        hash_input = f"{ct0[:16]}{auth_token[:16]}"
        short_hash = hashlib.md5(hash_input.encode()).hexdigest()[:8]
        username = f"token_{short_hash}"

    async def _add():
        pool = get_x_pool()
        # upstream twscrape: inserts, or refreshes the cookies of an existing name
        await pool.add_account_cookies(username, f"ct0={ct0}; auth_token={auth_token}")
        return True

    try:
        success = asyncio.run(_add())
        if success:
            console.print(f"[green]Account '{username}' added (or its cookies refreshed)[/green]")
            console.print("  Status: active, logged_in")
        else:
            console.print(f"[yellow]Account '{username}' already exists[/yellow]")
    except Exception as e:
        console.print(f"[red]Error: {e}[/red]")
        raise click.Abort()
