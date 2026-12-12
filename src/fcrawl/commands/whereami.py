"""Explicit installation and privacy-preserving local diagnostics for Mac location."""

import json

import click

from ..utils import location


@click.command(name="location")
@click.option("--doctor", is_flag=True, help="Verify version, signature and permission without taking a fix.")
@click.option("--update", is_flag=True, help="Rebuild with the original certificate and keep the previous app.")
@click.option("--rollback", is_flag=True, help="With --update, restore the previous signed app instead.")
@click.option("--uninstall", is_flag=True, help="Revoke consent and remove our helper, not macOS permissions.")
@click.option("--identity", metavar="SHA1", help="Apple Development fingerprint (default: the only valid one).")
@click.option("--yes", is_flag=True, help="Consent to setup or confirm an update; cannot grant macOS permission.")
def setup_location(doctor: bool, update: bool, rollback: bool, uninstall: bool,
                   identity: str | None, yes: bool):
    """Enable nearby searches on this Mac. Without setup, use places --near."""
    if sum((doctor, update, uninstall)) > 1 or (rollback and not update):
        raise click.UsageError("Choose one of --doctor, --update [--rollback], --uninstall.")
    if identity is not None and (doctor or uninstall or rollback):
        raise click.UsageError("--identity is for installation or rebuilding only.")
    try:
        if uninstall:
            location.uninstall()
            click.echo("已停用 fcrawl 定位；未變更 macOS 定位權限。")
            return
        if not doctor:
            if update:
                click.echo("更換定位程式後，macOS 可能需要重新授權。", err=True)
                question = "還原上一版定位程式？" if rollback else "更新定位程式？"
            else:
                click.echo(
                    "這台 Mac 會在查詢時定位一次，不儲存位置。whereami 不連 gateway。\n"
                    "places 未指定 --near 時，精確位置留在本機算距離；查詢文字和四捨五入到小數第 3 位的"
                    f"概略位置（約 100 公尺，仍可能辨識住家）會經 {location.TRUSTED_GATEWAY} 傳給 Serper。\n"
                    "同意一次後，能執行 fcrawl 的程式也能使用。macOS 會另行要求定位權限。"
                    "可用 fcrawl setup location --uninstall 撤回同意。", err=True,
                )
                question = "要在這台 Mac 啟用附近搜尋並向 macOS 要求定位權限嗎？"
            if not yes:
                if not click.get_text_stream("stdin").isatty():
                    raise click.ClickException("請在互動終端機確認，或經本人同意後使用 --yes。")
                click.confirm(question, default=False, abort=True, err=True)
        click.echo(location.setup(update=update, identity=identity, rollback=rollback, doctor=doctor))
    except location.LocationError as exc:
        raise click.ClickException(f"{exc.code}: {exc}") from None


@click.command()
@click.option("--json", "as_json", is_flag=True, help="Emit one JSON object (no coordinates by default).")
@click.option("--exact", is_flag=True, help="Reveal precise coordinates; terminal or chat history may retain them.")
def whereami(as_json: bool, exact: bool):
    """Check one local Mac fix without contacting the fcrawl gateway or Serper."""
    if exact:
        click.echo("注意：精確座標可能留在終端機或對話紀錄。", err=True)
    try:
        fix = location.locate()
    except location.LocationError as exc:
        if not as_json:
            raise click.ClickException(f"{exc.code}: {exc}") from None
        click.echo(json.dumps({"status": "error", "code": exc.code, "message": str(exc),
                               "creditsUsed": 0}, ensure_ascii=False))
        raise click.exceptions.Exit(1) from None

    accuracy = fix["horizontalAccuracyM"]
    approximate = accuracy > 100
    if as_json:
        result = {"source": "mac", "timestamp": fix["timestamp"], "horizontalAccuracyM": accuracy}
        if exact:
            result.update(lat=fix["lat"], lng=fix["lng"])
        if approximate:
            click.echo("定位精度超過 100 公尺，位置僅供約略參考。", err=True)
        click.echo(json.dumps(result, ensure_ascii=False, allow_nan=False))
    else:
        quality = "（約略）" if approximate else ""
        click.echo(f"Mac 定位｜{fix['timestamp']}｜精度約 {accuracy:.0f} m{quality}")
        if exact:
            click.echo(f"{fix['lat']},{fix['lng']}")
