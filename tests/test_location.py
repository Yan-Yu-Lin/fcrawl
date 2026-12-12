"""Offline Mac helper contract. Never invoke macOS tools, the keychain or CoreLocation."""

import json
import os
import stat
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from fcrawl.commands.whereami import setup_location, whereami
from fcrawl.utils import location as loc

SIGNER = "A" * 40
OTHER = "B" * 40
LAT, LNG = 12.345678, -65.432198
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def fix(time=NOW, **changes):
    return {"v": 1, "lat": LAT, "lng": LNG, "timestamp": time.isoformat().replace("+00:00", "Z"),
            "horizontalAccuracyM": 80, **changes}


@pytest.mark.parametrize("changes", [
    {"lat": 90.001}, {"lng": -180.01}, {"lat": True}, {"lng": "0"}, {"lat": float("nan")},
    {"horizontalAccuracyM": False}, {"horizontalAccuracyM": -1}, {"horizontalAccuracyM": float("inf")},
    {"timestamp": "2026-01-01"}, {"timestamp": "2026-02-30T00:00:00Z"}, {"timestamp": str(LAT)},
    {"time": NOW - timedelta(seconds=61)}, {"time": NOW + timedelta(seconds=6)},
])
def test_reject_unusable_fix(changes):
    with pytest.raises(loc.LocationError) as err:
        loc._fix(fix(**changes), NOW)
    assert err.value.code == "location_invalid"
    assert str(LAT) not in str(err.value) and "--near" in str(err.value)


def test_fix_boundaries_and_imprecision():
    assert loc._fix(fix(NOW - timedelta(seconds=60), horizontalAccuracyM=500), NOW)["lat"] == LAT
    assert loc._fix(fix(NOW + timedelta(seconds=5), horizontalAccuracyM=0), NOW)["lng"] == LNG
    with pytest.raises(loc.LocationError) as err:
        loc._fix(fix(horizontalAccuracyM=500.1), NOW)
    assert err.value.code == "location_inaccurate"


def test_no_consent_or_remote_session_never_launches_helper(tmp_path, monkeypatch):
    monkeypatch.setattr(loc, "_home", lambda: tmp_path)
    monkeypatch.setattr(loc, "_run", lambda *a, **kw: pytest.fail("no subprocess allowed"))
    missing = CliRunner().invoke(whereami, ["--json"])
    assert missing.exit_code == 1 and json.loads(missing.stdout)["code"] == "location_required"
    monkeypatch.setenv("SSH_CONNECTION", "remote")
    monkeypatch.setattr(loc, "_read_receipt", lambda _: {})
    with pytest.raises(loc.LocationError) as err:
        loc.locate()
    assert err.value.code == "location_required"


@pytest.fixture
def mac(tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("Mac file mode and ownership checks require POSIX")
    monkeypatch.setattr(loc, "_home", lambda: tmp_path)
    monkeypatch.setattr(loc, "_local_session", lambda: None)
    app = tmp_path / "Applications/FcrawlLocate.app"
    machine = SimpleNamespace(
        receipt=tmp_path / ".fcrawl-location.json", app=app, binary=app / "Contents/MacOS/whereami",
        identities=[SIGNER], dr=b"designated => identifier trust-me", builds=0, trusted=True,
        status={"v": 1, "status": "authorized"}, payload=None, modes=[],
    )

    def run(args, **kwargs):
        command = str(args[0])
        out = b""
        rc = 0
        if command == "/usr/bin/security":
            out = "".join(f'  {i}) {key} "Apple Development: Example"\n'
                          for i, key in enumerate(machine.identities, 1)).encode()
            out += f'  9) {OTHER} "Self Signed"\n'.encode()
        elif command == "/usr/bin/xcrun":
            machine.builds += 1
            Path(args[-1]).write_bytes(f"build {machine.builds}".encode())
        elif command == "/usr/bin/codesign":
            if "--verify" in args:
                assert "--strict" in args and any(f'certificate leaf = H"{SIGNER}"' in str(a) for a in args)
                rc = 0 if machine.trusted else 1
            elif "-dr" in args:
                out = machine.dr
            else:
                assert args[args.index("--sign") + 1] == SIGNER
                entitlements = Path(args[args.index("--entitlements") + 1]).read_bytes()
                assert loc.plistlib.loads(entitlements) == {"com.apple.security.personal-information.location": True}
        elif command == str(machine.binary):
            assert kwargs["cwd"] == "/" and "DYLD_INSERT_LIBRARIES" not in kwargs["env"]
            machine.modes.append(args[1])
            response = machine.status
            if args[1] == "--locate":
                response = machine.payload if machine.payload is not None else fix(datetime.now(timezone.utc))
            if response == "timeout":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"], output=str(LAT).encode())
            out = response if isinstance(response, bytes) else json.dumps(response).encode()
        elif command != "/usr/bin/xcode-select":
            pytest.fail(f"unexpected command: {command}")
        return subprocess.CompletedProcess(args, rc, out, f"private stderr {LNG}".encode())

    monkeypatch.setattr(loc, "subprocess", SimpleNamespace(run=run, DEVNULL=subprocess.DEVNULL,
                                                         TimeoutExpired=subprocess.TimeoutExpired))
    return machine


def setup(*flags):
    return CliRunner().invoke(setup_location, list(flags))


def test_no_console_or_login_manager_blocks_access(monkeypatch, tmp_path):
    if os.name != "posix":
        pytest.skip("Unix login session check")
    for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(loc, "Path", lambda _: tmp_path)
    monkeypatch.setattr(loc, "_run", lambda *a, **kw: SimpleNamespace(stdout=b"Background\n"))
    with pytest.raises(loc.LocationError) as err:
        loc._local_session()
    assert err.value.code == "location_required"


def test_refuse_to_replace_or_uninstall_an_unmanaged_bundle(mac):
    mac.binary.parent.mkdir(parents=True)
    mac.binary.write_bytes(b"not ours")
    assert setup("--yes").exit_code == 1
    setup("--uninstall")
    assert mac.binary.read_bytes() == b"not ours" and not mac.receipt.exists()


def test_consent_permission_doctor_and_removal(mac):
    refused = setup()
    assert refused.exit_code != 0 and not mac.receipt.exists() and not mac.builds
    assert "Serper" in refused.stderr and loc.TRUSTED_GATEWAY in refused.stderr
    mac.status = {"v": 1, "error": "location_denied"}
    denied = setup("--yes")
    assert denied.exit_code == 1 and "定位服務" in denied.stderr
    assert mac.modes == ["--authorize"] and stat.S_IMODE(mac.receipt.stat().st_mode) == 0o600
    assert setup("--doctor").exit_code == 1
    mac.status = {"v": 1, "status": "authorized"}
    assert setup("--doctor").exit_code == 0
    assert mac.modes == ["--authorize", "--status", "--status"]
    assert setup("--yes").exit_code == 0 and mac.builds == 1
    before = mac.receipt.read_bytes()
    assert set(loc.locate()) == {"lat", "lng", "timestamp", "horizontalAccuracyM"}
    assert before == mac.receipt.read_bytes() and str(LAT).encode() not in before
    assert setup("--uninstall").exit_code == 0
    assert not mac.app.exists() and not mac.receipt.exists()
    with pytest.raises(loc.LocationError) as err:
        loc.locate()
    assert err.value.code == "location_required"


def test_update_requires_original_identity_and_designated_requirement(mac):
    mac.identities.append(OTHER)
    assert setup("--yes").exit_code == 1 and not mac.builds
    assert setup("--yes", "--identity", SIGNER.lower()).exit_code == 0
    original = mac.binary.read_bytes()
    mac.identities = [OTHER]
    assert setup("--update", "--yes").exit_code == 1 and mac.builds == 1
    mac.identities = [SIGNER]
    mac.dr += b" or another-signer"
    assert setup("--update", "--yes").exit_code == 1
    assert mac.binary.read_bytes() == original and mac.modes == ["--authorize"]


def test_new_signature_failure_and_rollback(mac, monkeypatch):
    assert setup("--yes").exit_code == 0
    original = mac.binary.read_bytes()
    build = loc._build

    def changed_build(*args):
        build(*args)
        mac.dr += b" changed"

    with monkeypatch.context() as m:
        m.setattr(loc, "_build", changed_build)
        assert setup("--update", "--yes").exit_code == 1
        assert mac.binary.read_bytes() == original
    mac.dr = mac.dr.removesuffix(b" changed")
    assert setup("--update", "--yes").exit_code == 0
    updated = mac.binary.read_bytes()
    assert updated != original and mac.modes[-1] == "--status"
    with monkeypatch.context() as m:
        def no_space(*args):
            raise OSError("disk full")
        m.setattr(loc, "_save_receipt", no_space)
        assert setup("--update", "--yes").exit_code == 1
        assert mac.binary.read_bytes() == updated
    assert setup("--update", "--rollback", "--yes").exit_code == 0
    assert mac.binary.read_bytes() == original
    assert setup("--uninstall").exit_code == 0
    assert not list(mac.app.parent.iterdir())


def test_uninstall_retry_does_not_reenable_location(mac):
    assert setup("--yes").exit_code == 0
    mac.trusted = False
    assert setup("--uninstall").exit_code != 0
    mac.trusted = True
    with pytest.raises(loc.LocationError):
        loc.locate()
    assert setup("--uninstall").exit_code == 0 and not mac.app.exists()


@pytest.mark.parametrize("attack", ["signature", "executable", "symlink", "origin", "permissions"])
def test_untrusted_installation_never_runs_and_consent_is_revocable(mac, attack):
    assert setup("--yes").exit_code == 0
    if attack == "signature":
        mac.trusted = False
    elif attack == "executable":
        mac.binary.write_bytes(b"replaced")
    elif attack == "symlink":
        other = mac.binary.rename(mac.binary.with_name("other"))
        mac.binary.symlink_to(other)
    elif attack == "origin":
        mac.receipt.write_text(mac.receipt.read_text().replace(loc.TRUSTED_GATEWAY, "https://wrong.test"))
    else:
        mac.receipt.chmod(0o644)
    with pytest.raises(loc.LocationError) as err:
        loc.locate()
    assert err.value.code == "helper_untrusted" and mac.modes == ["--authorize"]
    assert setup("--uninstall").exit_code != 0
    assert mac.app.exists() and not mac.receipt.exists()


@pytest.mark.parametrize("payload,code", [
    ("timeout", "location_timeout"), (str(LAT).encode() + b" junk", "helper_incompatible"),
    ({"v": 2}, "helper_incompatible"), ({"v": 1, "error": str(LAT)}, "location_unavailable"),
    ({"v": 1, "error": "location_disabled"}, "location_disabled"),
    ({"v": 1, "error": "location_not_determined"}, "location_not_determined"),
])
def test_error_output_never_contains_subprocess_data_or_reprompts(mac, payload, code):
    assert setup("--yes").exit_code == 0
    mac.payload = payload
    result = CliRunner().invoke(whereami, ["--json"])
    assert result.exit_code == 1 and json.loads(result.stdout)["code"] == code
    assert str(LAT) not in result.output and str(LNG) not in result.output
    assert mac.modes == ["--authorize", "--locate"]


@pytest.mark.parametrize("as_json", [True, False])
def test_only_explicit_exact_reveals_coordinates(as_json, monkeypatch):
    monkeypatch.setattr(loc, "locate", lambda: fix(horizontalAccuracyM=101))
    flags = ["--json"] if as_json else []
    safe = CliRunner().invoke(whereami, flags)
    assert safe.exit_code == 0 and "約略" in safe.output
    assert str(LAT) not in safe.output and str(LNG) not in safe.output
    exact = CliRunner().invoke(whereami, flags + ["--exact"])
    assert str(LAT) in exact.stdout and str(LNG) in exact.stdout and "紀錄" in exact.stderr
    if as_json:
        assert set(json.loads(safe.stdout)) == {"source", "timestamp", "horizontalAccuracyM"}
        assert json.loads(exact.stdout)["lat"] == LAT


# MARK: fixed position (a desktop that never moves)

def test_fixed_position_needs_consent_and_stays_in_one_private_file(no_real_fixed_position, monkeypatch):
    path = no_real_fixed_position
    monkeypatch.setattr(loc, "locate", lambda: pytest.fail("a fixed position never asks the Mac"))
    assert loc.fixed() is None
    refused = setup("--fixed", f"{LAT},{LNG}")
    assert refused.exit_code != 0 and not path.exists()
    assert "Serper" in refused.stderr and loc.TRUSTED_GATEWAY in refused.stderr
    assert str(LAT) not in refused.output

    saved = setup("--fixed", f"{LAT},{LNG}", "--yes")
    assert saved.exit_code == 0 and str(LAT) not in saved.output and str(LNG) not in saved.output
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert loc.here() == {"source": "fixed", "lat": LAT, "lng": LNG}

    doctor = setup("--doctor")
    assert doctor.exit_code == 0 and "固定位置" in doctor.stdout and str(LAT) not in doctor.output
    safe = CliRunner().invoke(whereami, ["--json"])
    assert json.loads(safe.stdout) == {"source": "fixed"}
    exact = CliRunner().invoke(whereami, ["--json", "--exact"])
    assert json.loads(exact.stdout) == {"source": "fixed", "lat": LAT, "lng": LNG} and "紀錄" in exact.stderr

    assert setup("--clear-fixed").exit_code == 0 and not path.exists()
    assert "沒有" in setup("--clear-fixed").stdout


def test_fixed_position_from_stdin_keeps_coordinates_out_of_arguments(no_real_fixed_position):
    unconfirmed = CliRunner().invoke(setup_location, ["--fixed", "-"], input=f"{LAT},{LNG}\n")
    assert unconfirmed.exit_code != 0 and not no_real_fixed_position.exists()
    piped = CliRunner().invoke(setup_location, ["--fixed", "-", "--yes"], input=f" {LAT} , {LNG} \n")
    assert piped.exit_code == 0 and str(LAT) not in piped.output
    assert loc.fixed() == {"lat": LAT, "lng": LNG}


@pytest.mark.parametrize("value", ["91,0", "0,181", "nan,1", "1,inf", "24.1", "24,120,3", "台中車站", ""])
def test_fixed_position_rejects_anything_but_one_coordinate_pair(no_real_fixed_position, value):
    result = setup("--fixed", value, "--yes")
    assert result.exit_code == 2 and not no_real_fixed_position.exists()


@pytest.mark.parametrize("flags", [("--fixed", "1,2", "--doctor"), ("--fixed", "1,2", "--clear-fixed"),
                                   ("--clear-fixed", "--uninstall"), ("--fixed", "1,2", "--identity", SIGNER)])
def test_fixed_position_options_do_not_combine(no_real_fixed_position, flags):
    assert setup(*flags, "--yes").exit_code == 2 and not no_real_fixed_position.exists()


@pytest.mark.parametrize("record, code", [
    ({"v": 1, "consent": True, "gateway": "https://elsewhere.invalid", "lat": LAT, "lng": LNG}, "helper_untrusted"),
    ({"v": 1, "consent": False, "gateway": loc.TRUSTED_GATEWAY, "lat": LAT, "lng": LNG}, "helper_untrusted"),
    ({"v": 2, "consent": True, "gateway": loc.TRUSTED_GATEWAY, "lat": LAT, "lng": LNG}, "helper_untrusted"),
    ({"v": 1, "consent": True, "gateway": loc.TRUSTED_GATEWAY, "lat": 91, "lng": LNG}, "location_invalid"),
    ({"v": 1, "consent": True, "gateway": loc.TRUSTED_GATEWAY, "lat": True, "lng": LNG}, "location_invalid"),
    ({"v": 1, "consent": True, "gateway": loc.TRUSTED_GATEWAY, "lat": str(LAT), "lng": LNG}, "location_invalid"),
    ([LAT, LNG], "helper_untrusted"),
    ("not json", "helper_io"),
])
def test_a_tampered_fixed_position_is_refused_not_ignored(no_real_fixed_position, monkeypatch, record, code):
    # a broken file must not silently fall through to the Mac's own location
    monkeypatch.setattr(loc, "locate", lambda: pytest.fail("must not fall back to a Mac fix"))
    no_real_fixed_position.write_text(record if isinstance(record, str) else json.dumps(record))
    no_real_fixed_position.chmod(0o600)
    with pytest.raises(loc.LocationError) as err:
        loc.here()
    assert err.value.code == code and str(LAT) not in str(err.value)


def test_fixed_position_file_must_be_private_and_not_a_link(no_real_fixed_position, tmp_path):
    if os.name != "posix":
        pytest.skip("POSIX file modes")
    good = {"v": 1, "consent": True, "gateway": loc.TRUSTED_GATEWAY, "lat": LAT, "lng": LNG}
    no_real_fixed_position.write_text(json.dumps(good))
    no_real_fixed_position.chmod(0o644)
    with pytest.raises(loc.LocationError) as err:
        loc.fixed()
    assert err.value.code == "helper_untrusted"
    no_real_fixed_position.unlink()
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps(good))
    target.chmod(0o600)
    no_real_fixed_position.symlink_to(target)
    with pytest.raises(loc.LocationError):
        loc.fixed()
    assert setup("--fixed", "1,2", "--yes").exit_code == 1 and json.loads(target.read_text()) == good


def test_without_a_fixed_position_the_mac_is_asked(no_real_fixed_position, monkeypatch):
    monkeypatch.setattr(loc, "locate", lambda: {"lat": LAT, "lng": LNG, "horizontalAccuracyM": 40,
                                                "timestamp": "2026-01-01T00:00:00Z"})
    assert loc.here()["source"] == "mac" and loc.here()["horizontalAccuracyM"] == 40
