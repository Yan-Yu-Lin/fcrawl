"""Opt-in location: one-shot Mac fix, or a fixed position the user typed in for a computer
that never moves. No project config, network client or cache of Mac fixes."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from xml.parsers.expat import ExpatError

TRUSTED_GATEWAY = "https://fcrawl.arthurlin.dev"
_BUNDLE_ID = "dev.arthurlin.fcrawl-locate"
_APP = "FcrawlLocate.app"
_BACKUP = ".FcrawlLocate.previous.app"
_BINARY = Path("Contents/MacOS/whereami")
_RECEIPT = ".fcrawl-location.json"
_CODESIGN = "/usr/bin/codesign"
_VERSION = 1

_ERRORS = {
    "location_required": "這台電腦還沒設定位置。Mac：在圖形登入環境執行 fcrawl setup location（SSH 不支援定位）；"
                         "不會移動的電腦：fcrawl setup location --fixed LAT,LNG。",
    "location_disabled": "定位服務已關閉。請到「系統設定 → 隱私權與安全性 → 定位服務」開啟。",
    "location_denied": "定位被拒絕或受限制。請檢查「系統設定 → 隱私權與安全性 → 定位服務」的 FcrawlLocate。",
    "location_not_determined": "尚未授權定位。請在 Mac 上執行 fcrawl setup location 以要求授權。",
    "location_timeout": "等待定位或授權逾時，請用 fcrawl setup location --doctor 檢查。",
    "location_unavailable": "Mac 目前無法定位。",
    "location_invalid": "Mac 回傳的定位無效或時間不符。",
    "location_inaccurate": "定位誤差超過 500 公尺，無法可靠排序。",
    "helper_incompatible": "定位程式版本或回應不相容，請檢查 fcrawl setup location --update。",
    "helper_untrusted": "定位程式、路徑或同意紀錄未通過驗證。請檢查 ~/Applications/FcrawlLocate.app。",
    "helper_io": "無法存取定位程式或同意紀錄，請檢查檔案權限與可用空間。",
    "helper_build": "無法編譯定位程式，請檢查 Xcode Command Line Tools 和 Swift。",
    "helper_signing": "找不到有效且唯一的 Apple Development 簽署身分，或簽署失敗。請檢查 security find-identity -v -p codesigning，必要時用 --identity 指定原憑證的 SHA-1。",
    "helper_conflict": "安裝位置已有其他檔案，或沒有可還原的版本；未覆寫。",
}


class LocationError(Exception):
    """Only local, fixed messages may reach the terminal or agent."""

    def __init__(self, code: str):
        self.code = code if code in _ERRORS else "location_unavailable"
        super().__init__(_ERRORS[self.code] + " 附近搜尋可改用 --near 指定地標。")


def _home() -> Path:
    if sys.platform != "darwin":
        raise LocationError("location_required")
    import pwd  # Unix only; don't let .env/HOME redirect a trusted executable.

    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _run(*args: str | Path, error: str, timeout: int = 10) -> subprocess.CompletedProcess:
    # No shell, project working directory, DYLD_*/toolchain overrides or gateway secrets.
    try:
        result = subprocess.run(
            args, cwd="/", env={"HOME": str(_home()), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"},
            stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        raise LocationError("location_timeout" if error == "location_unavailable" else error) from None
    except OSError:
        raise LocationError(error) from None
    if result.returncode:
        raise LocationError(error)
    return result


def _local_session() -> None:
    if (any(key in os.environ for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"))
            or Path("/dev/console").stat().st_uid != os.getuid()
            or _run("/bin/launchctl", "managername", error="location_required").stdout.strip() != b"Aqua"):
        raise LocationError("location_required")


@contextmanager
def _safe_io():
    try:
        yield
    except (OSError, KeyError, ValueError, RecursionError, plistlib.InvalidFileException, ExpatError):
        raise LocationError("helper_io") from None


def _check_path(path: Path, *, directory: bool = False, private: bool = False) -> None:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & (0o077 if private else 0o022)):
        raise LocationError("helper_untrusted")


def _read_receipt(home: Path, *, revoked: bool = False) -> dict:
    path = home / (_RECEIPT + ".revoked" if revoked else _RECEIPT)
    if not os.path.lexists(path):
        raise LocationError("location_required")
    _check_path(path, private=True)
    record = json.loads(path.read_bytes())
    if (not isinstance(record, dict) or record.get("consent") is not True
            or record.get("gateway") != TRUSTED_GATEWAY
            or not isinstance(record.get("identity"), str)
            or not re.fullmatch(r"[A-F0-9]{40}", record["identity"])):
        raise LocationError("helper_untrusted")
    return record


def _save_receipt(home: Path, record: dict) -> None:
    temp = tempfile.NamedTemporaryFile(dir=home, delete=False)
    path = Path(temp.name)
    try:
        with temp:
            temp.write(json.dumps(record).encode("utf-8"))
        path.replace(home / _RECEIPT)
    finally:
        path.unlink(missing_ok=True)


def _inspect(app: Path, identity: str) -> dict:
    """Verify the signed bundle *and* the exact leaf cert, not just an embedded DR or team."""
    for directory in (app.parent, app, app / "Contents", app / "Contents/MacOS"):
        _check_path(directory, directory=True)
    binary = app / _BINARY
    _check_path(binary)
    info = app / "Contents/Info.plist"
    _check_path(info)
    requirement = f'identifier "{_BUNDLE_ID}" and anchor apple generic and certificate leaf = H"{identity}"'
    _run(_CODESIGN, "--verify", "--strict", "-R=" + requirement, app, error="helper_untrusted")
    display = _run(_CODESIGN, "-dr", "-", app, error="helper_untrusted")
    dr = re.findall(rb"^designated => (.+)$", display.stdout + b"\n" + display.stderr, re.MULTILINE)
    plist = plistlib.loads(info.read_bytes())
    if (len(dr) != 1 or not isinstance(plist, dict) or plist.get("CFBundleIdentifier") != _BUNDLE_ID
            or plist.get("CFBundleExecutable") != _BINARY.name):
        raise LocationError("helper_untrusted")
    with binary.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return {"version": plist.get("CFBundleVersion"), "requirement": hashlib.sha256(dr[0]).hexdigest(),
            "sha256": digest}


def _verify(app: Path, record: dict, key: str = "current") -> None:
    if _inspect(app, record["identity"]) != record.get(key):
        raise LocationError("helper_untrusted")


def _identity(requested: str | None) -> str:
    result = _run("/usr/bin/security", "find-identity", "-v", "-p", "codesigning", error="helper_signing")
    identities = {match.upper() for match in re.findall(
        r'^\s*\d+\) ([0-9a-fA-F]{40}) "Apple Development: [^"]+"\s*$',
        result.stdout.decode("utf-8", "replace"), re.MULTILINE,
    )}
    if requested is not None:
        identities.intersection_update([requested.upper()])
    if len(identities) != 1:
        raise LocationError("helper_signing")
    return identities.pop()


def _build(app: Path, identity: str) -> None:
    assets = resources.files("fcrawl").joinpath("assets", "location")
    binary = app / _BINARY
    binary.parent.mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(assets.joinpath("Info.plist").read_bytes())
    _run("/usr/bin/xcode-select", "-p", error="helper_build")
    with resources.as_file(assets.joinpath("main.swift")) as source:
        _run("/usr/bin/xcrun", "swiftc", "-swift-version", "5", "-target",
             f"{platform.machine()}-apple-macos11.0", "-O", source, "-o", binary,
             timeout=180, error="helper_build")
    # locationd suppresses the authorization prompt for a hardened runtime app
    # without this entitlement, even with usage descriptions in Info.plist.
    entitlements = app.parent / "location.entitlements"
    entitlements.write_bytes(plistlib.dumps({"com.apple.security.personal-information.location": True}))
    _run(_CODESIGN, "--force", "--sign", identity, "--options", "runtime",
         "--entitlements", entitlements, app, timeout=120, error="helper_signing")


def _install(home: Path, old: dict | None, identity: str | None, rollback: bool) -> None:
    apps = home / "Applications"
    app, backup = apps / _APP, apps / _BACKUP
    apps.mkdir(mode=0o700, exist_ok=True)
    _check_path(apps, directory=True)
    previous = old and old.get("previous")
    if old:
        _verify(app, old)
        if identity is not None and identity.upper() != old["identity"]:
            raise LocationError("helper_signing")
        identity = old["identity"]
    elif os.path.lexists(app):
        raise LocationError("helper_conflict")
    if previous:
        _verify(backup, old, "previous")
    elif rollback or os.path.lexists(backup):
        raise LocationError("helper_conflict")
    # Valid identities only: an expired, missing or rotated cert cannot silently replace the old one.
    signer = _identity(identity)
    with tempfile.TemporaryDirectory(prefix=".fcrawl-", dir=apps) as stage:
        candidate = Path(stage) / _APP
        if not rollback:
            _build(candidate, signer)
            new = _inspect(candidate, signer)
        else:
            new = previous
        if new["version"] != str(_VERSION):
            raise LocationError("helper_incompatible")
        if old and new["requirement"] != old["current"]["requirement"]:
            raise LocationError("helper_untrusted")
        record = {"consent": True, "gateway": TRUSTED_GATEWAY, "identity": signer,
                  "current": new, "previous": old and old["current"]}
        # All renames are on the same volume. Undo in reverse order on any failure,
        # including a failure to publish the new private receipt.
        with ExitStack() as undo:
            if previous:
                saved = candidate if rollback else Path(stage) / _BACKUP
                backup.rename(saved)
                undo.callback(saved.rename, backup)
            if old:
                app.rename(backup)
                undo.callback(backup.rename, app)
            candidate.rename(app)
            undo.callback(app.rename, candidate)
            _save_receipt(home, record)
            undo.pop_all()


def uninstall() -> None:
    """Revoke consent even if an app was replaced; never delete an unverified bundle."""
    with _safe_io():
        home = _home()
        active = home / _RECEIPT
        revoked = home / (_RECEIPT + ".revoked")
        if os.path.lexists(active):
            active.replace(revoked)  # stop location now; keep identity for cleanup retries
        if not os.path.lexists(revoked):
            return
        record = _read_receipt(home, revoked=True)
        for name, key in ((_APP, "current"), (_BACKUP, "previous")):
            app = home / "Applications" / name
            if record.get(key) and os.path.lexists(app):
                _verify(app, record, key)
                shutil.rmtree(app)
        revoked.unlink()


def _invoke(home: Path, mode: str) -> dict:
    record = _read_receipt(home)
    _local_session()
    app = home / "Applications" / _APP
    _verify(app, record)
    if record["current"]["version"] != str(_VERSION):
        raise LocationError("helper_incompatible")
    result = _run(app / _BINARY, mode, error="location_unavailable",
                  timeout=95 if mode == "--authorize" else 12)
    try:
        data = json.loads(result.stdout)
    except (ValueError, RecursionError):
        raise LocationError("helper_incompatible") from None
    if not isinstance(data, dict) or type(data.get("v")) is not int or data["v"] != _VERSION:
        raise LocationError("helper_incompatible")
    if "error" in data:
        code = data["error"]
        raise LocationError(code if isinstance(code, str) else "helper_incompatible")
    if mode != "--locate" and data != {"v": _VERSION, "status": "authorized"}:
        raise LocationError("helper_incompatible")
    return data


def setup(*, update: bool = False, identity: str | None = None, rollback: bool = False,
          doctor: bool = False) -> str:
    """Called only after CLI confirmation, except for the strictly read-only doctor."""
    with _safe_io():
        home = _home()
        if not doctor:
            _local_session()
            if update:
                _install(home, _read_receipt(home), identity, rollback)
            elif not os.path.lexists(home / _RECEIPT):
                _install(home, None, identity, False)
        _invoke(home, "--status" if doctor or update else "--authorize")
        return f"FcrawlLocate v{_VERSION}：簽章驗證通過，定位已授權 (authorized)。"


def _fix(data: dict, now: datetime) -> dict:
    if data.keys() != {"v", "lat", "lng", "horizontalAccuracyM", "timestamp"}:
        raise LocationError("helper_incompatible")
    for key, low, high in (("lat", -90, 90), ("lng", -180, 180), ("horizontalAccuracyM", 0, math.inf)):
        value = data[key]
        if (type(value) not in (int, float) or not low <= value <= high
                or isinstance(value, float) and not math.isfinite(value)):
            raise LocationError("location_invalid")
    stamp = data["timestamp"]
    if not isinstance(stamp, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", stamp):
        raise LocationError("location_invalid")
    try:
        age = (now - datetime.fromisoformat(stamp)).total_seconds()
    except ValueError:
        raise LocationError("location_invalid") from None
    if not -5 <= age <= 60:
        raise LocationError("location_invalid")
    if data["horizontalAccuracyM"] > 500:
        raise LocationError("location_inaccurate")
    return {k: v for k, v in data.items() if k != "v"}


def locate() -> dict:
    """One validated fix, never a permission prompt. The caller must not log the result."""
    with _safe_io():
        data = _invoke(_home(), "--locate")
        return _fix(data, datetime.now(timezone.utc))


# MARK: fixed position (a desktop that never moves; the only choice off macOS)

_FIXED = ".fcrawl-location-fixed.json"


def _fixed_path() -> Path:
    # Same rule as places._credentials: a project directory or HOME override
    # must not choose where "near me" is. Path.home() is the fallback off Unix.
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir) / _FIXED
    except (ImportError, KeyError):
        return Path.home() / _FIXED


def _own_private(path: Path) -> None:
    if os.name == "posix":
        _check_path(path, private=True)
    elif not path.is_file() or path.is_symlink():
        raise LocationError("helper_untrusted")


def fixed() -> dict | None:
    """The position stored by `fcrawl setup location --fixed`, or None when unset."""
    with _safe_io():
        path = _fixed_path()
        if not os.path.lexists(path):
            return None
        _own_private(path)
        record = json.loads(path.read_bytes())
        if (not isinstance(record, dict) or record.get("v") != 1 or record.get("consent") is not True
                or record.get("gateway") != TRUSTED_GATEWAY):
            raise LocationError("helper_untrusted")
        for key, limit in (("lat", 90), ("lng", 180)):
            value = record.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > limit:
                raise LocationError("location_invalid")
        return {"lat": float(record["lat"]), "lng": float(record["lng"])}


def set_fixed(lat: float, lng: float) -> None:
    """Called only after CLI confirmation. The file never leaves this computer."""
    if not all(math.isfinite(v) for v in (lat, lng)) or abs(lat) > 90 or abs(lng) > 180:
        raise LocationError("location_invalid")
    with _safe_io():
        path = _fixed_path()
        if os.path.lexists(path):
            _own_private(path)  # never write through a symlink or someone else's file
        record = {"v": 1, "consent": True, "gateway": TRUSTED_GATEWAY, "lat": lat, "lng": lng}
        temp = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".fcrawl-", delete=False)  # 0600
        staged = Path(temp.name)
        try:
            with temp:
                temp.write(json.dumps(record).encode("utf-8"))
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def clear_fixed() -> bool:
    with _safe_io():
        path = _fixed_path()
        if not os.path.lexists(path):
            return False
        _own_private(path)
        path.unlink()
        return True


def here() -> dict:
    """Where "near me" is on this computer: the fixed position when one is set, else one
    Mac fix. `source` is "fixed" or "mac"; only a Mac fix has an accuracy and a timestamp."""
    position = fixed()
    if position is not None:
        return {"source": "fixed", **position}
    return {"source": "mac", **locate()}
