"""Explicit installation and privacy-preserving local diagnostics for this computer's location."""

import json
import math
import sys
import unicodedata

import click

from ..utils import location


def _pair(text: str) -> tuple[float, float]:
    parts = unicodedata.normalize("NFKC", text).strip().split(",")
    try:
        if len(parts) != 2:
            raise ValueError
        lat, lng = (float(part.strip()) for part in parts)
        if not (math.isfinite(lat) and math.isfinite(lng) and abs(lat) <= 90 and abs(lng) <= 180):
            raise ValueError
    except ValueError:
        raise click.UsageError("--fixed needs LAT,LNG, for example 24.137,120.687.") from None
    return lat, lng


def _confirm(question: str, yes: bool) -> None:
    if not yes:
        if not click.get_text_stream("stdin").isatty():
            raise click.ClickException("請在互動終端機確認，或經本人同意後使用 --yes。")
        click.confirm(question, default=False, abort=True, err=True)


@click.command(name="location")
@click.option("--fixed", metavar="LAT,LNG", help="A computer that never moves: use these coordinates instead "
                                                 "of a Mac fix (- reads one line from stdin). Works on any OS.")
@click.option("--clear-fixed", is_flag=True, help="Forget the fixed position.")
@click.option("--doctor", is_flag=True, help="Verify version, signature and permission without taking a fix.")
@click.option("--update", is_flag=True, help="Rebuild with the original certificate and keep the previous app.")
@click.option("--rollback", is_flag=True, help="With --update, restore the previous signed app instead.")
@click.option("--uninstall", is_flag=True, help="Revoke consent and remove our helper, not macOS permissions.")
@click.option("--identity", metavar="SHA1", help="Apple Development fingerprint (default: the only valid one).")
@click.option("--yes", is_flag=True, help="Consent to setup or confirm an update; cannot grant macOS permission.")
def setup_location(fixed: str | None, clear_fixed: bool, doctor: bool, update: bool, rollback: bool,
                   uninstall: bool, identity: str | None, yes: bool):
    """Enable nearby searches: a Mac fix per search, or --fixed for a desktop. Otherwise use places --near."""
    if sum((fixed is not None, clear_fixed, doctor, update, uninstall)) > 1 or (rollback and not update):
        raise click.UsageError("Choose one of --fixed, --clear-fixed, --doctor, --update [--rollback], --uninstall.")
    if identity is not None and (doctor or uninstall or rollback or fixed is not None or clear_fixed):
        raise click.UsageError("--identity is for installation or rebuilding only.")
    try:
        if fixed is not None:
            # stdin keeps coordinates out of shell history; the line is read before any prompt
            lat, lng = _pair(sys.stdin.readline(256) if fixed == "-" else fixed)
            if fixed == "-" and not yes:
                raise click.ClickException("--fixed - 讀 stdin，無法再互動確認；經本人同意後加上 --yes。")
            click.echo(
                "這是給不會移動的電腦用的（桌機、伺服器）；筆電請不要用。座標只存在這台電腦的 "
                f"~/{location._FIXED}（只有你能讀），fcrawl 不會另外上傳。\n"
                "places 未指定 --near 時，精確位置留在本機算距離；查詢文字和四捨五入到小數第 3 位的"
                f"概略位置（約 100 公尺，仍可能辨識住家）會經 {location.TRUSTED_GATEWAY} 傳給 Serper。\n"
                "設定後，能執行 fcrawl 的程式也能使用，而且優先於 Mac 定位。電腦搬家要重設；"
                "可用 fcrawl setup location --clear-fixed 清除。", err=True,
            )
            _confirm("要把這組座標設成這台電腦的固定位置嗎？", yes)
            location.set_fixed(lat, lng)
            click.echo("已設定這台電腦的固定位置；places 未指定 --near 時會用它。")
            return
        if clear_fixed:
            click.echo("已清除固定位置。" if location.clear_fixed() else "沒有設定固定位置。")
            return
        if doctor and location.fixed() is not None:
            click.echo("固定位置：已設定，places 未指定 --near 時優先使用（不取 Mac 定位）。")
            return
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
            _confirm(question, yes)
        click.echo(location.setup(update=update, identity=identity, rollback=rollback, doctor=doctor))
    except location.LocationError as exc:
        raise click.ClickException(f"{exc.code}: {exc}") from None


@click.command()
@click.option("--json", "as_json", is_flag=True, help="Emit one JSON object (no coordinates by default).")
@click.option("--exact", is_flag=True, help="Reveal precise coordinates; terminal or chat history may retain them.")
def whereami(as_json: bool, exact: bool):
    """Check where "near me" is on this computer (fixed position or one Mac fix).

    Never contacts the fcrawl gateway or Serper.
    """
    if exact:
        click.echo("注意：精確座標可能留在終端機或對話紀錄。", err=True)
    try:
        fix = location.here()
    except location.LocationError as exc:
        if not as_json:
            raise click.ClickException(f"{exc.code}: {exc}") from None
        click.echo(json.dumps({"status": "error", "code": exc.code, "message": str(exc),
                               "creditsUsed": 0}, ensure_ascii=False))
        raise click.exceptions.Exit(1) from None

    if fix["source"] == "fixed":
        if as_json:
            result = {"source": "fixed"}
            if exact:
                result.update(lat=fix["lat"], lng=fix["lng"])
            click.echo(json.dumps(result, ensure_ascii=False, allow_nan=False))
        else:
            click.echo("固定位置｜由 fcrawl setup location --fixed 設定，不取 Mac 定位")
            if exact:
                click.echo(f"{fix['lat']},{fix['lng']}")
        return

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
