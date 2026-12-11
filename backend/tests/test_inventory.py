"""Packages and checks: parsing, due rules, the sweep, ingest and the API."""

import re
import textwrap
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml

from app import inventory as inv
from app import inventory_sweep as sweeper
from app.api import inventory as inventory_api
from app.config import Settings, load_config, parse_config
from app.models import InventoryRead
from app.salt.client import SaltApiUnavailable
from tests.conftest import T0
from tests.test_api import Api
from tests.test_commands import CSRF, JID, FakeSalt, make_api

ROVER_CLI = "/opt/rover/bin/rover-cli --version || true"
CONTAINERS = "podman ps --format '{{.Names}}={{.Image}}'"


def settings_with(checks: dict[str, str]) -> Settings:
    text = (
        "salt_api: {url: 'https://salt.test:8000', username: brine, password: x}\n"
        "auth: {provider: none}\n"
    )
    inventory = yaml.safe_dump({"inventory": {"checks": checks}}, sort_keys=False)
    return parse_config(text + inventory, {})


def ok(stdout: str) -> dict[str, Any]:
    return {"retcode": 0, "stdout": stdout, "stderr": ""}


def test_sources_are_packages_then_the_checks() -> None:
    assert inv.sources(settings_with({})) == ["packages"]
    settings = settings_with({"rover-cli": ROVER_CLI, "containers": CONTAINERS})
    assert inv.sources(settings) == ["packages", "rover-cli", "containers"]


def test_packages_are_name_to_version() -> None:
    # Several versions are joined the way Salt writes them (pkg_resource.stringify).
    assert inv.parse_packages({"bash": "5.2", "kernel": ["6.1", "6.2"]}) == (
        {"bash": "5.2", "kernel": "6.1,6.2"},
        None,
        False,
    )


def test_package_versions_that_arent_strings_are_written_out() -> None:
    data = {"odd": None, "num": 7, "mixed": ["1.0", 2]}
    assert inv.parse_packages(data) == ({"odd": "None", "num": "7", "mixed": "1.0,2"}, None, False)


def test_a_package_answer_that_isnt_a_dict_is_an_error() -> None:
    assert inv.parse_packages("'pkg.list_pkgs' is not available.") == (
        {},
        "unexpected answer: 'pkg.list_pkgs' is not available.",
        False,
    )
    _, error, _ = inv.parse_packages("x" * 500)
    assert error == "unexpected answer: " + "x" * 200


def test_an_empty_package_list_is_an_error() -> None:
    # A locked or broken dpkg/rpm database gives {}; a real system always has packages.
    assert inv.parse_packages({}) == ({}, "the package list was empty", False)


def test_packages_skip_long_names_and_cut_long_values() -> None:
    # Neither makes the answer truncated: a name too long to store can never be stored, so
    # nothing stored goes missing, and a cut value is still there.
    longest = "b" * inv.MAX_NAME
    data = {"a" * (inv.MAX_NAME + 1): "1", longest: "2", "big": "v" * (inv.MAX_VALUE + 1)}
    assert inv.parse_packages(data) == ({longest: "2", "big": "v" * inv.MAX_VALUE}, None, False)


def test_control_characters_are_dropped() -> None:
    # PostgreSQL text can't hold NUL, and /proc/device-tree/model ends in one.
    assert inv.parse_packages({"pkg\x00": "1.0\x1b\t2"}) == ({"pkg": "1.0\t2"}, None, False)
    model = ok("NVIDIA Jetson Xavier NX\x00")
    assert inv.parse_check(model) == ({"": "NVIDIA Jetson Xavier NX"}, None, False)
    # A name of only control characters is an empty name, so the line is skipped.
    assert inv.parse_check(ok("\x00=x\nweb=y\x07\n")) == ({"web": "y"}, None, False)
    assert inv.parse_check(ok("\x00\n\x1b\n")) == ({}, None, False)
    assert inv.parse_packages({"\x00": "1", "bash": "5.2"}) == ({"bash": "5.2"}, None, False)
    _, error, _ = inv.parse_check({"retcode": 1, "stdout": "", "stderr": "bad\x00 thing"})
    assert error == "exit 1: bad thing"
    _, error, _ = inv.parse_check({"retcode": "2\x00", "stdout": "", "stderr": ""})
    assert error == "exit 2"
    _, error, _ = inv.parse_packages("nul\x00")
    assert error == "unexpected answer: nul"


@pytest.mark.parametrize(
    ("stdout", "items"),
    [
        (
            "web=ghcr.io/acme/web:1.4\ndb=postgres:16\n",
            {"web": "ghcr.io/acme/web:1.4", "db": "postgres:16"},
        ),
        ("rover-cli 1.2.0\n", {"": "rover-cli 1.2.0"}),
        ("", {}),
        ("  \n", {}),
        ("a=1\nplain line\n", {"": "a=1\nplain line"}),
        (" web = x=y \n\n", {"web": "x=y"}),
        ("=orphan\nweb=x\n", {"web": "x"}),
    ],
)
def test_check_output(stdout: str, items: dict[str, str]) -> None:
    assert inv.parse_check(ok(stdout)) == (items, None, False)


def test_a_check_without_a_retcode_is_read_as_a_success() -> None:
    assert inv.parse_check({"stdout": "1.2.0"}) == ({"": "1.2.0"}, None, False)


def test_a_failing_check_is_an_error_not_an_empty_answer() -> None:
    items, error, _ = inv.parse_check(
        {"retcode": 127, "stdout": "", "stderr": "sh: podman: not found\nmore"}
    )
    assert items == {} and error == "exit 127: sh: podman: not found"
    # No stderr: the first line of stdout; no output at all: just the code.
    answer = {"retcode": 2, "stdout": "\nusage: rover-cli\n", "stderr": ""}
    assert inv.parse_check(answer) == ({}, "exit 2: usage: rover-cli", False)
    assert inv.parse_check({"retcode": 1, "stdout": "", "stderr": ""}) == ({}, "exit 1", False)
    _, error, _ = inv.parse_check({"retcode": 1, "stdout": "", "stderr": "e" * 500})
    assert error == "exit 1: " + "e" * 200


def test_an_answer_that_isnt_a_dict_is_an_error() -> None:
    assert inv.parse_check("'cmd.run_all' is not available.") == (
        {},
        "unexpected answer: 'cmd.run_all' is not available.",
        False,
    )
    _, error, _ = inv.parse_check("x" * 500)
    assert error == "unexpected answer: " + "x" * 200


def test_check_entries_stop_at_max_entries() -> None:
    exactly = "".join(f"k{i}=v\n" for i in range(inv.MAX_ENTRIES))
    items, error, truncated = inv.parse_check(ok(exactly))
    assert len(items) == inv.MAX_ENTRIES and error is None and not truncated
    more = "".join(f"k{i}=v\n" for i in range(inv.MAX_ENTRIES + 10))
    items, error, truncated = inv.parse_check(ok(more))
    assert list(items) == [f"k{i}" for i in range(inv.MAX_ENTRIES)]
    assert error is None and truncated


def test_check_output_past_max_text_is_cut_at_a_whole_line() -> None:
    value = "v" * 1000
    line = f"k000={value}\n"
    stdout = "".join(f"k{i:03}={value}\n" for i in range(100))
    assert len(stdout) > inv.MAX_TEXT
    items, error, truncated = inv.parse_check(ok(stdout))
    # The line the cut went through is left out, not kept as half an entry.
    whole = inv.MAX_TEXT // len(line)
    assert list(items) == [f"k{i:03}" for i in range(whole)]
    assert set(items.values()) == {value}
    assert error is None and truncated


def test_lines_that_end_at_max_text_are_all_kept() -> None:
    # 64 lines of exactly 1024 characters fill MAX_TEXT; the cut falls between lines.
    value = "v" * (1024 - len("k00=\n"))
    stdout = "".join(f"k{i:02}={value}\n" for i in range(70))
    assert stdout[: inv.MAX_TEXT].count("\n") == 64 and stdout[inv.MAX_TEXT - 1] == "\n"
    items, error, truncated = inv.parse_check(ok(stdout))
    assert list(items) == [f"k{i:02}" for i in range(64)]
    assert error is None and truncated


@pytest.mark.parametrize("before", ["", "\n", "\n \n\x00\n"])
def test_one_long_line_past_max_text_is_one_cut_value(before: str) -> None:
    # No whole line with anything in it fits: the long line is kept (and cut), not lost.
    items, error, truncated = inv.parse_check(ok(before + "x" * 70_000))
    assert items == {"": "x" * inv.MAX_VALUE}
    assert error is None and truncated


def test_lines_are_split_on_newlines_only() -> None:
    # Unicode line breaks inside a line don't start a new one; a CRLF ends a line.
    stdout = "x=1\u2028y=2\x85z\nw=3\r\n"
    assert inv.parse_check(ok(stdout)) == ({"x": "1\u2028y=2\x85z", "w": "3"}, None, False)


def test_check_entries_skip_long_names_and_cut_long_values() -> None:
    # Not truncated: only MAX_ENTRIES and MAX_TEXT cut an answer short.
    stdout = "a" * (inv.MAX_NAME + 1) + "=1\nweb=x\n"
    assert inv.parse_check(ok(stdout)) == ({"web": "x"}, None, False)
    stdout = "web=" + "v" * (inv.MAX_VALUE + 1)
    assert inv.parse_check(ok(stdout)) == ({"web": "v" * inv.MAX_VALUE}, None, False)
    stdout = "y" * (inv.MAX_VALUE + 1)
    assert inv.parse_check(ok(stdout)) == ({"": "y" * inv.MAX_VALUE}, None, False)


def test_check_named_matches_the_configured_command() -> None:
    settings = settings_with({"rover-cli": ROVER_CLI, "containers": CONTAINERS})
    assert inv.check_named(settings, [CONTAINERS]) == "containers"
    assert inv.check_named(settings, [ROVER_CLI, {"python_shell": True}]) == "rover-cli"
    assert inv.check_named(settings, ["podman ps"]) is None
    assert inv.check_named(settings, []) is None
    assert inv.check_named(settings, [42]) is None
    assert inv.check_named(settings, CONTAINERS) is None
    assert inv.check_named(settings, None) is None


@pytest.mark.parametrize(
    ("source", "name", "key"),
    [
        ("packages", "rover-agent", "@packages:rover-agent"),
        ("packages", "libc6:i386", "@packages:libc6:i386"),
        ("containers", "web", "@containers:web"),
        ("rover-cli", "", "@rover-cli"),
    ],
)
def test_keys_round_trip(source: str, name: str, key: str) -> None:
    assert inv.key_of(source, name) == key
    assert inv.parse_key(key) == (source, name)


@pytest.mark.parametrize("key", ["app_version", "os:family", "@", ""])
def test_grain_paths_are_not_inventory_keys(key: str) -> None:
    assert inv.parse_key(key) is None


def test_inventory_keys_start_with_an_at_sign() -> None:
    # Grain paths never do. "@" alone is a key too, but names nothing (parse_key gives None).
    assert all(inv.is_key(k) for k in ("@packages:bash", "@rover-cli", "@"))
    assert not any(inv.is_key(k) for k in ("app_version", "os:family", "a@b", ""))


def test_versions_sort_like_package_managers() -> None:
    key = partial(inv.version_key, package=True)
    versions = ["2.10.0", "2.9.1", "10.0", "2.9", "2.9.1-1ubuntu1", "1:1.0-1"]
    assert sorted(versions, key=key) == [
        "2.9",
        "2.9.1",
        "2.9.1-1ubuntu1",
        "2.10.0",
        "10.0",
        "1:1.0-1",
    ]
    assert key("1:1.0-1") > key("2.10-1")  # the epoch comes first
    assert key("1.0~rc1-1") < key("1.0-1")  # ~ comes before anything,
    assert key("1.0~rc1") < key("1.0")  # even the end
    assert key("1.0~rc1") < key("1.0~rc2")
    # A colon after something other than digits isn't an epoch.
    assert key("ghcr.io/acme/web:1.4") < key("ghcr.io/acme/web:1.10")
    # A digit to str.isdigit(), but not a number: text, and no crash.
    assert sorted(["²", "2"], key=key) == ["2", "²"]


def test_check_values_sort_in_natural_order() -> None:
    # A check prints free text, such as a port mapping or a time: no epoch, and ~ is a
    # character like any other.
    key = partial(inv.version_key, package=False)
    assert key("8080:80") < key("9000")
    assert sorted(["10:30", "9:45", "10:05"], key=key) == ["9:45", "10:05", "10:30"]
    assert key("1.0") < key("1.0~rc1") < key("1.0~rc2")
    assert sorted(["²", "2"], key=key) == ["2", "²"]


@pytest.mark.parametrize(
    ("fun", "changes"),
    [
        ("state.apply", True),
        ("state.highstate", True),
        ("pkg.install", True),
        ("cmd.run", True),
        ("docker.pull", True),
        ("file.managed", True),
        ("archive.extracted", True),
        ("cp.get_file", True),
        ("service.restart", True),
        ("pip.install", True),
        ("snap.install", True),
        ("flatpak.install", True),
        ("npm.install", True),
        # A person's cmd.run_all can install things; brine's own checks are told apart by user.
        ("cmd.run_all", True),
        ("test.ping", False),
        ("grains.items", False),
        ("pkg.list_pkgs", False),
        # Shows or checks what a state would do, without doing it. state.test is state.apply
        # with test=True.
        ("state.show_sls", False),
        ("state.show_highstate", False),
        ("state.show_lowstate", False),
        ("state.test", False),
        ("state.sls_exists", False),
        ("state.id_exists", False),
        ("state.sls", True),
        ("state.single", True),
    ],
)
def test_jobs_that_may_change_software(fun: str, changes: bool) -> None:
    assert inv.may_change_software(fun, []) is changes


@pytest.mark.parametrize(
    ("args", "changes"),
    [
        # A dry run: keyword arguments come as a dict (the salt CLI sends them so) or as a
        # name=value string (a salt-api client can).
        (["web", {"test": True, "__kwarg__": True}], False),
        (["web", "test=True"], False),
        (["web", "test=true"], False),
        ([{"test": "True"}], False),
        ([{"test": 1}], False),
        (["web"], True),
        (["web", {"test": False}], True),
        (["web", "test=False"], True),
        (["web", {"pillar": {"test": True}}], True),  # a pillar value, not the flag
        (["test"], True),  # the state named "test"
        (None, True),
    ],
)
def test_a_dry_run_changes_nothing(args: Any, changes: bool) -> None:
    assert inv.may_change_software("state.apply", args) is changes


def test_only_state_functions_honour_test_true() -> None:
    # pkg.install ignores test=True and installs anyway, so it's still worth reading again.
    assert inv.may_change_software("pkg.install", ["rover-agent", "test=True"])
    assert inv.may_change_software("cmd.run", ["apt-get install -y x", {"test": True}])


def test_acl_without_checks_is_just_the_package_list() -> None:
    assert inv.acl_lines(settings_with({})) == "- '*':\n  - pkg.list_pkgs$\n"


def test_acl_allows_exactly_each_check_command() -> None:
    settings = settings_with({"rover-cli": ROVER_CLI, "containers": CONTAINERS})
    text = inv.acl_lines(settings)
    assert text == (
        "- '*':\n"
        "  - pkg.list_pkgs$\n"
        "  - cmd.run_all$:\n"
        "      args:\n"
        "        - '^/opt/rover/bin/rover\\-cli\\ \\-\\-version\\ \\|\\|\\ true$'\n"
        "  - cmd.run_all$:\n"
        "      args:\n"
        "        - '^podman\\ ps\\ \\-\\-format\\ ''\\{\\{\\.Names\\}\\}=\\{\\{\\.Image\\}\\}''$'\n"
    )
    # It's YAML Salt reads as one rule per check, each matching only its own command, the way
    # Salt matches eauth arguments (re.match on each positional argument, in order). Only the
    # command is pinned: Salt doesn't constrain other arguments or kwargs (shell, env, runas).
    [rules] = yaml.safe_load(text)
    funs = rules["*"]
    # Function names are regexes Salt matches from the start: $ allows just that function.
    assert funs[0] == "pkg.list_pkgs$" and re.match(funs[0], "pkg.list_pkgs")
    assert all(not re.match(name, f"{name[:-1]}_more") for f in funs[1:] for name in f)
    patterns = [fun["cmd.run_all$"]["args"] for fun in funs[1:]]
    assert len(patterns) == 2
    for [pattern], command in zip(patterns, [ROVER_CLI, CONTAINERS], strict=True):
        assert re.match(pattern, command)
        assert not re.match(pattern, command + "; reboot")
        assert not re.match(pattern, "x" + command)


def test_the_demo_salt_account_has_the_lines_brine_asks_for() -> None:
    """The demo master's ACL carries what brine writes out for demo/brine.yaml, word for word,
    so a check changed on one side only fails here rather than on the demo."""
    demo = Path(__file__).resolve().parents[2] / "demo"
    settings = load_config(demo / "brine.yaml", {})
    assert settings.inventory.checks
    conf = (demo / "master.d" / "brine-demo.conf").read_text(encoding="utf-8")
    # In brine's list under external_auth: pam: brine:, six spaces in.
    assert textwrap.indent(inv.acl_lines(settings), " " * 6) in conf


def _state(
    asked_jid: str | None = None,
    asked_at: datetime | None = None,
    answered_at: datetime | None = None,
    wanted_at: datetime | None = None,
) -> inv.ReadState:
    return inv.ReadState(
        asked_jid=asked_jid, asked_at=asked_at, answered_at=answered_at, wanted_at=wanted_at
    )


def test_due_rules() -> None:
    every, minute = timedelta(hours=6), timedelta(minutes=1)
    read = _state(answered_at=T0)
    assert inv.is_due(None, now=T0, every=every, back_at=None)
    assert not inv.is_due(read, now=T0 + timedelta(hours=1), every=every, back_at=None)
    assert inv.is_due(read, now=T0 + every, every=every, back_at=None)
    # Back online since brine last asked (both by brine's clock), or never asked by brine (the
    # answer was someone else's).
    by_brine = _state(asked_at=T0, answered_at=T0 + timedelta(seconds=5))
    back = T0 + 5 * minute
    assert inv.is_due(by_brine, now=T0 + timedelta(hours=1), every=every, back_at=back)
    assert not inv.is_due(by_brine, now=T0 + timedelta(hours=1), every=every, back_at=T0)
    assert inv.is_due(read, now=T0 + timedelta(hours=1), every=every, back_at=T0 - minute)
    # Not the master's clock: an answer stamped before the comeback (the master's clock is
    # behind brine's) doesn't make brine ask again.
    behind = _state(asked_at=back + minute, answered_at=back - minute)
    assert not inv.is_due(behind, now=back + 2 * minute, every=every, back_at=back)
    # Wanted again (a start, a job), once that time comes.
    wanted = _state(answered_at=T0, wanted_at=T0 + 2 * minute)
    assert not inv.is_due(wanted, now=T0 + minute, every=every, back_at=None)
    assert inv.is_due(wanted, now=T0 + 2 * minute, every=every, back_at=None)
    # brine's ask is out: not asked again until ANSWER_WAIT has passed, even when due.
    asked = T0 + timedelta(hours=7)
    waiting = _state(asked_jid="A1", asked_at=asked, answered_at=T0)
    assert not inv.is_due(waiting, now=asked + minute, every=every, back_at=None)
    assert inv.is_due(waiting, now=asked + inv.ANSWER_WAIT, every=every, back_at=None)
    never_answered = _state(asked_jid="A1", asked_at=T0)
    assert not inv.is_due(never_answered, now=T0 + minute, every=every, back_at=None)
    assert inv.is_due(never_answered, now=T0 + inv.ANSWER_WAIT, every=every, back_at=None)
    # Answered: nothing is out any more.
    answered = _state(asked_at=T0, answered_at=T0 + timedelta(seconds=5))
    assert not inv.is_due(answered, now=T0 + minute, every=every, back_at=None)


def test_a_want_stays_until_brines_answer_clears_it() -> None:
    every = timedelta(hours=6)
    t1, t2, t3, t4 = (T0 + timedelta(minutes=m) for m in (1, 2, 3, 4))
    # Asked at T0, then a job at T1 wants a read (and forgets that ask). The old ask's answer
    # arrives at T2: it isn't brine's answer, so the want stays.
    old_answer = _state(asked_at=T0, answered_at=t2, wanted_at=t1)
    assert inv.is_due(old_answer, now=t2, every=every, back_at=None)
    # Asked again at T3: waiting for that answer, not asked again.
    asked_again = _state(asked_jid="A2", asked_at=t3, answered_at=t2, wanted_at=t1)
    assert not inv.is_due(asked_again, now=t4, every=every, back_at=None)
    # Its answer clears the want.
    met = _state(asked_at=t3, answered_at=t4)
    assert not inv.is_due(met, now=t4, every=every, back_at=None)
    # The clocks aren't compared: brine's ask is out whatever the master stamped the last
    # answer with (here, a master clock ahead of brine's).
    skewed = _state(asked_jid="A1", asked_at=T0, answered_at=t4, wanted_at=t1)
    assert not inv.is_due(skewed, now=t2, every=every, back_at=None)


def test_a_lost_answer_is_asked_again_whatever_the_ask_was_for() -> None:
    every, minute = timedelta(hours=6), timedelta(minutes=1)
    back = T0 + timedelta(hours=1)
    asked = back + timedelta(seconds=15)
    # Asked for a comeback (answered before it went), and for the refresh (someone else's
    # answer came in since, but brine's never did). Waited for, then asked again.
    for_comeback = _state(asked_jid="A1", asked_at=asked, answered_at=back - minute)
    for_refresh = _state(asked_jid="A1", asked_at=asked, answered_at=asked + minute)
    for read, back_at in ((for_comeback, back), (for_refresh, None)):
        wait = asked + inv.ANSWER_WAIT
        assert not inv.is_due(read, now=wait - minute, every=every, back_at=back_at)
        assert inv.is_due(read, now=wait, every=every, back_at=back_at)


def test_a_want_is_asked_again_when_its_answer_is_lost() -> None:
    every = timedelta(hours=6)
    t1, t3 = T0 + timedelta(minutes=1), T0 + timedelta(minutes=3)
    # Wanted at T1 and asked at T3, but no answer came (a dropped return, a reconnect).
    lost = _state(asked_jid="A1", asked_at=t3, answered_at=T0, wanted_at=t1)
    assert not inv.is_due(lost, now=t3 + timedelta(minutes=1), every=every, back_at=None)
    assert inv.is_due(lost, now=t3 + inv.ANSWER_WAIT, every=every, back_at=None)


def test_an_ask_that_matched_no_minion_is_waited_for_too() -> None:
    every = timedelta(hours=6)
    # No minion matched, so salt-api started no job: brine still waits before asking again,
    # rather than asking on every sweep.
    nothing = _state(asked_jid=inv.NO_JOB, asked_at=T0, answered_at=T0 - every)
    assert not inv.is_due(nothing, now=T0 + timedelta(seconds=15), every=every, back_at=None)
    assert inv.is_due(nothing, now=T0 + inv.ANSWER_WAIT, every=every, back_at=None)
    # Salt's jids are digits, so no answer can be taken for it.
    assert not inv.NO_JOB.isdigit()


def test_the_credit_window_covers_the_wait_and_one_lost_answer() -> None:
    assert inv.CREDIT_WINDOW > inv.AFTER_JOB + inv.ANSWER_WAIT


def test_the_ask_made_for_a_job_is_past_the_clock_margin() -> None:
    # It comes AFTER_JOB after the job, so it's never taken as sent before it.
    assert inv.CLOCK_MARGIN < inv.AFTER_JOB


# --- the sweep and Read now -----------------------------------------------------------------

SECOND, MINUTE = timedelta(seconds=1), timedelta(minutes=1)
ONLINE = ["dock-01", "rover-01", "rover-02"]  # make_api: rover-03 offline, rover-04 pending
CHECKS = yaml.safe_dump(
    {"inventory": {"checks": {"rover-cli": ROVER_CLI, "containers": CONTAINERS}}}, sort_keys=False
)


@pytest.fixture
def admin(tmp_path: Path) -> Iterator[tuple[Api, FakeSalt]]:
    yield from make_api(tmp_path, "admin")


@pytest.fixture
def with_checks(tmp_path: Path) -> Iterator[tuple[Api, FakeSalt]]:
    yield from make_api(tmp_path, "admin", CHECKS)


def runtime(api: Api) -> Any:
    return api.client.app.state.runtime  # type: ignore[attr-defined]


def sweep(api: Api, now: datetime) -> None:
    api.seed(sweeper.sweep, runtime(api), now)


def read_of(api: Api, mid: str, source: str = "packages") -> InventoryRead | None:
    async def get() -> InventoryRead | None:
        async with runtime(api).sessions() as s:
            return await s.get(InventoryRead, (mid, source))  # type: ignore[no-any-return]

    return api.seed(get)  # type: ignore[no-any-return]


def answer(
    api: Api, mid: str, entries: dict[str, str], *, at: datetime, source: str = "packages"
) -> None:
    """The minion answers brine's ask still out."""
    read = read_of(api, mid, source)
    assert read is not None and read.asked_jid is not None
    api.seed(api.ingest.inventory_read, mid, source, entries, at=at, jid=read.asked_jid)


def calls(salt: FakeSalt) -> list[tuple[str, dict[str, Any]]]:
    return [(fun, kw) for kind, fun, kw in salt.calls if kind == "local_async"]


def test_connected_minions_are_asked_once_until_due(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    sweep(api, now)
    # One job for all of them; not rover-03 (offline) or rover-04 (pending).
    assert calls(salt) == [
        ("pkg.list_pkgs", {"tgt": "dock-01,rover-01,rover-02", "tgt_type": "list"})
    ]
    read = read_of(api, "rover-01")
    assert read is not None and (read.asked_at, read.asked_jid) == (now, JID)
    sweep(api, now + MINUTE)  # waiting for the answers
    assert len(salt.calls) == 1
    sweep(api, now + inv.ANSWER_WAIT)  # none came: asked again
    assert salt.asked("pkg.list_pkgs") == ONLINE * 2


def test_answered_minions_wait_for_the_refresh(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    sweep(api, now)
    for mid in ONLINE:
        answer(api, mid, {"bash": "5.2"}, at=now + 5 * SECOND)
    sweep(api, now + inv.ANSWER_WAIT)
    assert len(salt.calls) == 1
    # refresh_hours (6) after the answers, with a fresh presence check then.
    due = now + 5 * SECOND + timedelta(hours=6)
    api.seed(api.ingest.presence, ONLINE, at=due - SECOND, method="events")
    sweep(api, due - SECOND)
    assert len(salt.calls) == 1
    sweep(api, due)
    assert salt.asked("pkg.list_pkgs") == ONLINE * 2


def test_a_job_wants_a_read_shortly_after(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    sweep(api, now)
    for mid in ONLINE:
        answer(api, mid, {"bash": "5.2"}, at=now + 5 * SECOND)
    job_at = now + MINUTE
    api.seed(api.ingest.inventory_job_done, "rover-01", jid="J1", user="alice", at=job_at)
    sweep(api, job_at + inv.AFTER_JOB - SECOND)
    assert len(salt.calls) == 1
    sweep(api, job_at + inv.AFTER_JOB)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, "rover-01"]
    read = read_of(api, "rover-01")
    assert read is not None and read.asked_at == job_at + inv.AFTER_JOB


def test_a_minion_that_came_back_is_asked(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    sweep(api, now)
    for mid in ONLINE:
        answer(api, mid, {"bash": "5.2"}, at=now + 5 * SECOND)
    # rover-02 drops off and comes back after its answer; rover-03 comes back, never read.
    api.seed(api.ingest.presence_change, new=[], lost=["rover-02"], at=now + 10 * SECOND)
    back = ["rover-02", "rover-03"]
    api.seed(api.ingest.presence_change, new=back, lost=[], at=now + 20 * SECOND)
    sweep(api, now + MINUTE)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, *back]
    # Once asked after it came back, it isn't asked again: its latest change is the comeback,
    # not the drop.
    for mid in back:
        answer(api, mid, {"bash": "5.2"}, at=now + MINUTE + SECOND)
    sweep(api, now + inv.ANSWER_WAIT + MINUTE)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, *back]


def test_a_lost_answer_after_a_comeback_is_asked_again(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    sweep(api, now)
    for mid in ONLINE:
        answer(api, mid, {"bash": "5.2"}, at=now + 5 * SECOND)
    api.seed(api.ingest.presence_change, new=[], lost=["rover-02"], at=now + 10 * SECOND)
    api.seed(api.ingest.presence_change, new=["rover-02"], lost=[], at=now + 20 * SECOND)
    asked = now + MINUTE
    sweep(api, asked)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, "rover-02"]
    # Its answer never comes: waited for, then asked again.
    sweep(api, asked + inv.ANSWER_WAIT - SECOND)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, "rover-02"]
    sweep(api, asked + inv.ANSWER_WAIT)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, "rover-02", "rover-02"]


def test_a_lost_answer_to_the_refresh_is_asked_again(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    sweep(api, now)
    for mid in ONLINE:
        answer(api, mid, {"bash": "5.2"}, at=now + 5 * SECOND)
    due = now + 5 * SECOND + timedelta(hours=6)
    api.seed(api.ingest.presence, ONLINE, at=due, method="events")
    sweep(api, due)
    assert salt.asked("pkg.list_pkgs") == ONLINE * 2
    # No answer comes back to brine, though a person's own read of rover-01 does.
    api.seed(api.ingest.inventory_read, "rover-01", "packages", {"bash": "5.2"}, at=due, jid=None)
    sweep(api, due + inv.ANSWER_WAIT - SECOND)
    assert salt.asked("pkg.list_pkgs") == ONLINE * 2
    sweep(api, due + inv.ANSWER_WAIT)
    assert salt.asked("pkg.list_pkgs") == ONLINE * 3


def test_a_minion_that_came_back_is_asked_once_whatever_the_masters_clock(
    admin: tuple[Api, FakeSalt],
) -> None:
    api, salt = admin
    behind = 30 * SECOND  # the master's clock is this far behind brine's
    now = datetime.now(UTC)
    sweep(api, now)
    for mid in ONLINE:
        answer(api, mid, {"bash": "5.2"}, at=now + SECOND - behind)
    api.seed(api.ingest.presence_change, new=[], lost=["rover-02"], at=now + 10 * SECOND)
    back = now + 20 * SECOND  # by brine's clock, like its asks
    api.seed(api.ingest.presence_change, new=["rover-02"], lost=[], at=back)
    asked = back + 15 * SECOND
    sweep(api, asked)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, "rover-02"]
    # Its answer is stamped before it came back, by the master's clock: still not asked again.
    answer(api, "rover-02", {"bash": "5.2"}, at=asked + SECOND - behind)
    for later in (15 * SECOND, MINUTE, inv.ANSWER_WAIT):
        sweep(api, asked + later)
    assert salt.asked("pkg.list_pkgs") == [*ONLINE, "rover-02"]


def test_checks_are_asked_with_their_exact_command(with_checks: tuple[Api, FakeSalt]) -> None:
    api, salt = with_checks
    sweep(api, datetime.now(UTC))
    target = "dock-01,rover-01,rover-02"
    assert calls(salt) == [
        ("pkg.list_pkgs", {"tgt": target, "tgt_type": "list"}),
        ("cmd.run_all", {"tgt": target, "arg": [ROVER_CLI], "tgt_type": "list"}),
        ("cmd.run_all", {"tgt": target, "arg": [CONTAINERS], "tgt_type": "list"}),
    ]
    # Each source waits for its own job.
    reads = [read_of(api, "rover-01", source) for source in ("packages", "rover-cli", "containers")]
    assert [r.asked_jid for r in reads if r] == [JID, str(int(JID) + 1), str(int(JID) + 2)]


def test_each_sweep_asks_a_batch_per_source(
    with_checks: tuple[Api, FakeSalt], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, salt = with_checks
    monkeypatch.setattr(sweeper, "BATCH", 2)
    now = datetime.now(UTC)
    sweep(api, now)
    assert [kw["tgt"] for _, kw in calls(salt)] == ["dock-01,rover-01"] * 3
    sweep(api, now + 15 * SECOND)
    assert [kw["tgt"] for _, kw in calls(salt)][3:] == ["rover-02"] * 3


def test_whoever_was_asked_longest_ago_goes_first(
    admin: tuple[Api, FakeSalt], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, salt = admin
    monkeypatch.setattr(sweeper, "BATCH", 2)
    now = datetime.now(UTC)
    # None answered: dock-01 was asked a while ago, rover-01 before that, rover-02 never.
    for mid, at in (("dock-01", now - inv.ANSWER_WAIT), ("rover-01", now - 2 * inv.ANSWER_WAIT)):
        api.seed(api.ingest.inventory_asked, [mid], "packages", at=at, jid="A1")
    sweep(api, now)
    # Never asked first, then the longest wait; by ID alone, dock-01 would always be first.
    assert salt.asked("pkg.list_pkgs") == ["rover-01", "rover-02"]
    sweep(api, now + 15 * SECOND)
    assert salt.asked("pkg.list_pkgs")[2:] == ["dock-01"]


def test_nobody_is_asked_on_stale_presence(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    sweep(api, datetime.now(UTC) + timedelta(hours=1))  # no presence check for an hour
    assert salt.calls == []


def test_a_refused_source_is_remembered_until_asking_works(
    admin: tuple[Api, FakeSalt],
) -> None:
    api, salt = admin
    salt.forbidden.add("pkg.list_pkgs")
    now = datetime.now(UTC)
    sweep(api, now)
    refused = api.seed(api.ingest.get_state, inv.REFUSED_STATE)
    assert "isn't allowed to run pkg.list_pkgs" in refused["packages"]
    # Not asked again on every sweep: each refusal makes brine log in to salt-api again.
    sweep(api, now + MINUTE)
    assert len(salt.calls) == 1
    salt.forbidden.clear()
    sweep(api, now + inv.ANSWER_WAIT)
    assert salt.asked("pkg.list_pkgs") == ONLINE * 2
    assert api.seed(api.ingest.get_state, inv.REFUSED_STATE) == {}


def test_asking_again_when_salt_api_fails(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    salt.start_error = SaltApiUnavailable("can't reach salt-api")
    now = datetime.now(UTC)
    sweep(api, now)
    assert read_of(api, "rover-01") is None  # nothing was asked
    assert api.seed(api.ingest.get_state, inv.REFUSED_STATE) is None
    salt.start_error = None
    sweep(api, now + 15 * SECOND)
    assert salt.asked("pkg.list_pkgs") == ONLINE * 2


def test_an_ask_that_matched_no_minion_is_waited_for(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin

    async def matched_nothing(tgt: str, fun: str, **kwargs: Any) -> str | None:
        salt.calls.append(("local_async", fun, {"tgt": tgt, **kwargs}))
        return None

    salt.local_async = matched_nothing  # type: ignore[method-assign]
    now = datetime.now(UTC)
    sweep(api, now)
    read = read_of(api, "rover-01")
    assert read is not None and read.asked_jid == inv.NO_JOB
    sweep(api, now + 15 * SECOND)
    assert len(salt.calls) == 1
    # Asked again every ANSWER_WAIT, not on every sweep.
    sweep(api, now + inv.ANSWER_WAIT)
    assert len(salt.calls) == 2
    sweep(api, now + inv.ANSWER_WAIT + 15 * SECOND)
    assert len(salt.calls) == 2


SOURCES = ("packages", "rover-cli", "containers")


def test_ask_now_for_the_fleet_is_asked_by_the_sweep(
    with_checks: tuple[Api, FakeSalt], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, salt = with_checks
    monkeypatch.setattr(sweeper, "BATCH", 2)
    rt, now = runtime(api), datetime.now(UTC)
    sweep(api, now)
    sweep(api, now + 15 * SECOND)
    for mid in ONLINE:  # everyone has answered everything: nothing is due
        for source in SOURCES:
            answer(api, mid, {}, at=now + 20 * SECOND, source=source)
    later = now + 30 * SECOND
    queued = api.seed(sweeper.ask_now, rt, None, later)
    assert (queued.asked, queued.queued, queued.failed, queued.reason) == (ONLINE, True, {}, None)
    assert len(salt.calls) == 6  # nothing sent: the sweep asks them, BATCH at a time
    sweep(api, later)
    assert [kw["tgt"] for _, kw in calls(salt)][6:] == ["dock-01,rover-01"] * 3
    sweep(api, later + 15 * SECOND)
    assert [kw["tgt"] for _, kw in calls(salt)][9:] == ["rover-02"] * 3
    with pytest.raises(sweeper.Throttled, match="in a minute") as caught:
        api.seed(sweeper.ask_now, rt, None, later)  # once a minute for everyone
    assert 0 < caught.value.retry_after <= 60


def test_ask_now_for_one_minion_asks_it_directly(with_checks: tuple[Api, FakeSalt]) -> None:
    api, salt = with_checks
    rt, now = runtime(api), datetime.now(UTC)
    one = api.seed(sweeper.ask_now, rt, "rover-01", now)
    assert (one.asked, one.queued, one.failed, one.reason) == (["rover-01"], False, {}, None)
    assert [(fun, kw["tgt"]) for fun, kw in calls(salt)] == [
        ("pkg.list_pkgs", "rover-01"),
        ("cmd.run_all", "rover-01"),
        ("cmd.run_all", "rover-01"),
    ]
    with pytest.raises(sweeper.Throttled, match="in a few seconds") as caught:
        api.seed(sweeper.ask_now, rt, "rover-01", now)
    assert 0 < caught.value.retry_after <= 10
    offline = api.seed(sweeper.ask_now, rt, "rover-03", now)
    assert (offline.asked, offline.reason) == ([], "rover-03 isn't online")
    # Nothing went out, so it may be asked again straight away.
    assert api.seed(sweeper.ask_now, rt, "rover-03", now).reason == "rover-03 isn't online"


def test_asking_minions_one_by_one_is_capped(
    admin: tuple[Api, FakeSalt], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, salt = admin
    monkeypatch.setattr(sweeper, "ONE_BY_ONE_PER_MINUTE", 2)
    rt, now = runtime(api), datetime.now(UTC)
    # An attempt that asked nobody counts too.
    assert api.seed(sweeper.ask_now, rt, "rover-03", now).reason == "rover-03 isn't online"
    assert api.seed(sweeper.ask_now, rt, "dock-01", now).asked == ["dock-01"]
    with pytest.raises(sweeper.Throttled, match="one by one") as caught:
        api.seed(sweeper.ask_now, rt, "rover-01", now)
    assert 0 < caught.value.retry_after <= 60
    assert salt.asked("pkg.list_pkgs") == ["dock-01"]
    # The whole fleet can still be asked.
    assert api.seed(sweeper.ask_now, rt, None, now).asked == ONLINE


# --- the API ---------------------------------------------------------------------------------

HOUR = timedelta(hours=1)


def read(
    api: Api, mid: str, entries: dict[str, str], at: datetime, source: str = "packages"
) -> None:
    api.seed(api.ingest.inventory_read, mid, source, entries, at=at, jid=None)


def seed_agent(api: Api, at: datetime) -> None:
    """rover-agent 2.10.0 on rover-01 (read an hour before `at`) and rover-03, 2.9.1 on
    rover-02, and not on dock-01."""
    read(api, "rover-01", {"rover-agent": "2.10.0", "bash": "5.2"}, at - HOUR)
    read(api, "rover-02", {"rover-agent": "2.9.1", "bash": "5.2"}, at)
    read(api, "rover-03", {"rover-agent": "2.10.0", "bash": "5.2"}, at)
    read(api, "dock-01", {"bash": "5.2"}, at)


def values(api: Api, key: str) -> Any:
    return api.get("/api/inventory/values", key=key)


def when(text: str | None) -> datetime | None:
    return None if text is None else datetime.fromisoformat(text)


def test_a_checks_values_are_listed_in_natural_order(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    read(api, "rover-01", {"": "8080:80"}, now, source="rover-cli")
    read(api, "rover-02", {"": "9000"}, now, source="rover-cli")
    # Not 8080:80 first, as a package version with epoch 8080 would be.
    assert [v["text"] for v in values(api, "@rover-cli")["values"]] == ["9000", "8080:80"]


def test_values_split_versions_missing_and_unknown(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    seed_agent(api, now)
    d = values(api, "@packages:rover-agent")
    # Newest version first: 2.10 comes after 2.9.
    assert d["values"] == [
        {"value": "2.10.0", "text": "2.10.0", "minions": ["rover-01", "rover-03"]},
        {"value": "2.9.1", "text": "2.9.1", "minions": ["rover-02"]},
    ]
    assert (d["key"], d["source"], d["name"], d["kind"], d["total"]) == (
        "@packages:rover-agent",
        "packages",
        "rover-agent",
        "package",
        4,
    )
    assert (d["missing"], d["unknown"], d["failed"], d["refused"]) == (["dock-01"], [], [], None)
    assert (when(d["oldest_read_at"]), when(d["newest_read_at"])) == (now - HOUR, now)


def test_never_read_minions_are_unknown_not_missing(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    read(api, "rover-01", {"rover-agent": "2.4.1"}, now)
    # Only a failed answer: couldn't read. Pending and rejected keys aren't counted at all.
    api.seed(api.ingest.inventory_failed, "rover-02", "packages", "locked", at=now, jid=None)
    api.seed(api.ingest.key_event, "rover-05", "reject")
    for mid in ("rover-04", "rover-05"):
        read(api, mid, {"rover-agent": "2.3.0"}, now)
    d = values(api, "@packages:rover-agent")
    assert [(v["text"], v["minions"]) for v in d["values"]] == [("2.4.1", ["rover-01"])]
    assert (d["total"], d["missing"]) == (4, [])
    assert (d["unknown"], d["failed"]) == (["dock-01", "rover-03"], ["rover-02"])


def test_a_failed_last_answer_is_couldnt_read_unless_a_good_read_says(
    with_checks: tuple[Api, FakeSalt],
) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)

    def failed(mid: str, at: datetime) -> None:
        api.seed(api.ingest.inventory_failed, mid, "containers", "exit 1", at=at, jid=None)

    def cut_short(mid: str, images: dict[str, str], at: datetime) -> None:
        api.seed(
            api.ingest.inventory_read, mid, "containers", images, at=at, jid=None, truncated=True
        )

    # dock-01: a whole read, then a failure: the last good read still says.
    read(api, "dock-01", {"db": "postgres:16"}, now - HOUR, source="containers")
    failed("dock-01", now)
    # rover-01: cut short without it, then a failure: couldn't read.
    cut_short("rover-01", {"db": "postgres:16"}, now - HOUR)
    failed("rover-01", now)
    # rover-02: a failure, then a good read: the failure is over.
    failed("rover-02", now - HOUR)
    read(api, "rover-02", {"web": "web:1.4"}, now, source="containers")
    # rover-03: cut short without it, nothing failed: no answer yet, as far as it goes.
    cut_short("rover-03", {"db": "postgres:16"}, now)
    d = values(api, "@containers:web")
    assert [(v["text"], v["minions"]) for v in d["values"]] == [("web:1.4", ["rover-02"])]
    assert (d["missing"], d["failed"], d["unknown"]) == (["dock-01"], ["rover-01"], ["rover-03"])


def test_values_say_when_salt_api_refuses_the_source(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    why = "brine's Salt account isn't allowed to run pkg.list_pkgs"
    api.seed(api.ingest.set_state_entry, inv.REFUSED_STATE, "packages", why)
    d = values(api, "@packages:rover-agent")
    assert (d["refused"], d["values"], d["oldest_read_at"], d["newest_read_at"]) == (
        why,
        [],
        None,
        None,
    )
    assert d["unknown"] == ["dock-01", "rover-01", "rover-02", "rover-03"]


def test_values_of_a_check(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    read(api, "rover-01", {"": "rover-cli 1.2.0"}, now, source="rover-cli")
    read(api, "rover-02", {}, now, source="rover-cli")  # printed nothing: not there
    d = values(api, "@rover-cli")
    assert (d["source"], d["name"], d["kind"]) == ("rover-cli", "", "check")
    assert [(v["text"], v["minions"]) for v in d["values"]] == [("rover-cli 1.2.0", ["rover-01"])]
    assert (d["missing"], d["unknown"]) == (["rover-02"], ["dock-01", "rover-03"])
    assert values(api, "@rover-cli:")["key"] == "@rover-cli"  # the key as brine writes it


def test_a_read_cut_short_without_the_entry_is_unknown(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    # Truncated: an entry the answer doesn't list may be past the cut.
    for mid, images in (("rover-01", {"db": "postgres:16"}), ("rover-02", {"web": "web:1.4"})):
        api.seed(
            api.ingest.inventory_read, mid, "containers", images, at=now, jid=None, truncated=True
        )
    read(api, "dock-01", {"db": "postgres:16"}, now, source="containers")
    d = values(api, "@containers:web")
    assert [(v["text"], v["minions"]) for v in d["values"]] == [("web:1.4", ["rover-02"])]
    assert (d["missing"], d["unknown"]) == (["dock-01"], ["rover-01", "rover-03"])


def test_keys_list_checks_and_find_packages(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    seed_agent(api, now)
    read(api, "rover-04", {"rover-agent": "2.3.0"}, now)  # pending: not counted
    read(api, "rover-01", {"": "rover-cli 1.2.0"}, now, source="rover-cli")
    read(api, "rover-01", {"web": "ghcr.io/acme/web:1.4"}, now, source="containers")
    images = {"web": "ghcr.io/acme/web:1.5", "db": "postgres:16"}
    read(api, "rover-02", images, now, source="containers")
    read(api, "rover-01", {"x": "1"}, now, source="old-check")  # no longer configured
    # Without a search: every check's entries, then the packages that differ across the fleet
    # (bash is 5.2 everywhere).
    assert [(k["key"], k["kind"], k["minions"]) for k in api.get("/api/inventory/keys")] == [
        ("@containers:db", "check", 1),
        ("@containers:web", "check", 2),
        ("@rover-cli", "check", 1),
        ("@packages:rover-agent", "package", 3),
    ]
    # A search finds packages by part of their name, whatever the case.
    assert api.get("/api/inventory/keys", q="AGENT") == [
        {
            "key": "@packages:rover-agent",
            "source": "packages",
            "name": "rover-agent",
            "kind": "package",
            "minions": 3,
        }
    ]
    # Checks are searched too (entry or check name), so they can't crowd packages out.
    assert [k["key"] for k in api.get("/api/inventory/keys", q="web")] == ["@containers:web"]
    assert [k["key"] for k in api.get("/api/inventory/keys", q="cli")] == ["@rover-cli"]
    assert api.get("/api/inventory/keys", q="%") == []  # matched as typed, not as a pattern
    assert len(api.get("/api/inventory/keys", limit=1)) == 1
    assert api.client.get("/api/inventory/keys", params={"limit": 0}).status_code == 422


def test_a_search_puts_the_package_named_exactly_first(with_checks: tuple[Api, FakeSalt]) -> None:
    # However many longer names sort before it, the one asked for by name makes the cut.
    api, _ = with_checks
    now = datetime.now(UTC)
    read(api, "rover-01", {"libaaa-perl": "1", "libbbb-perl": "1", "perl": "5.36"}, now)
    assert [k["key"] for k in api.get("/api/inventory/keys", q="Perl", limit=2)] == [
        "@packages:perl",
        "@packages:libaaa-perl",
    ]


def test_check_entries_keep_their_order_beside_packages_that_differ(
    with_checks: tuple[Api, FakeSalt],
) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    # Packages curl and db differ, in that order; the containers check has a db entry too.
    read(api, "rover-01", {"curl": "8.0", "db": "1.0"}, now)
    read(api, "rover-02", {"curl": "8.1", "db": "1.1"}, now)
    images = {"db": "postgres:16", "web": "ghcr.io/acme/web:1.4"}
    read(api, "rover-01", images, now, source="containers")
    assert [k["key"] for k in api.get("/api/inventory/keys")] == [
        "@containers:db",
        "@containers:web",
        "@packages:curl",
        "@packages:db",
    ]


def test_keys_without_checks(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    assert api.get("/api/inventory/keys") == []
    seed_agent(api, datetime.now(UTC))
    runtime(api).memo.clear()
    assert [k["key"] for k in api.get("/api/inventory/keys")] == ["@packages:rover-agent"]
    found = api.get("/api/inventory/keys", q="agent")
    assert [(k["key"], k["minions"]) for k in found] == [("@packages:rover-agent", 3)]


def test_packages_that_differ_across_the_fleet(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    same = {"bash": "5.2", "nano": "7.2"}
    both = {"curl": "8.0", "zlib": "1.3", "acl": "2.3", "vim": "9.1"}
    read(api, "rover-01", {**same, **both}, now)
    read(api, "rover-02", {**same, **both, "curl": "8.1", "zlib": "1.2"}, now)  # other versions
    read(api, "dock-01", {**same, "curl": "8.0", "zlib": "1.3"}, now)  # no acl or vim
    # Neither a read cut short nor a pending key counts, whatever they list.
    api.seed(
        api.ingest.inventory_read,
        "rover-03",
        "packages",
        {"bash": "4.0"},
        at=now,
        jid=None,
        truncated=True,
    )
    read(api, "rover-04", {**same, "nano": "6.0"}, now)
    found = api.get("/api/inventory/keys")
    # Different versions first, then packages only some have; each by name.
    assert [(k["key"], k["kind"], k["minions"]) for k in found] == [
        ("@packages:curl", "package", 3),
        ("@packages:zlib", "package", 3),
        ("@packages:acl", "package", 2),
        ("@packages:vim", "package", 2),
    ]
    assert [k["key"] for k in api.get("/api/inventory/keys", limit=1)] == ["@packages:curl"]


def test_packages_that_differ_are_kept_a_minute(
    admin: tuple[Api, FakeSalt], monkeypatch: pytest.MonkeyPatch
) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    for mid in ("rover-01", "rover-02"):
        read(api, mid, {"bash": "5.2", "curl": "8.0"}, now)
    assert api.get("/api/inventory/keys") == []
    read(api, "rover-02", {"bash": "5.2", "curl": "8.1"}, now + HOUR)
    assert api.get("/api/inventory/keys") == []  # as worked out a moment ago
    monkeypatch.setattr(inventory_api, "DIFFERING_SECONDS", 0)
    assert [k["key"] for k in api.get("/api/inventory/keys")] == ["@packages:curl"]


def test_changes_newest_first_by_key_and_by_minion(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    seed_agent(api, now)
    read(api, "rover-02", {"rover-agent": "2.10.0", "bash": "5.2"}, now + MINUTE)
    read(api, "rover-02", {"rover-agent": "2.10.0", "bash": "5.3"}, now + 2 * MINUTE)
    # dock-01 gets it from alice's job, and brine's read after it finds it.
    job_at, asked = now + 3 * MINUTE, now + 3 * MINUTE + inv.AFTER_JOB
    api.seed(api.ingest.inventory_job_done, "dock-01", jid="J1", user="alice", at=job_at)
    api.seed(api.ingest.inventory_asked, ["dock-01"], "packages", at=asked, jid="A1")
    found = {"rover-agent": "2.10.0", "bash": "5.2"}
    api.seed(api.ingest.inventory_read, "dock-01", "packages", found, at=asked, jid="A1")

    by_key = api.get("/api/inventory/changes", key="@packages:rover-agent")
    assert [(c["minion_id"], c["old"], c["new"], c["jid"], c["user"]) for c in by_key] == [
        ("dock-01", None, "2.10.0", "J1", "alice"),
        ("rover-02", "2.9.1", "2.10.0", None, None),
    ]
    upgrade = by_key[1]
    assert (upgrade["source"], upgrade["name"]) == ("packages", "rover-agent")
    assert (when(upgrade["since"]), when(upgrade["at"])) == (now, now + MINUTE)
    by_minion = api.get("/api/inventory/changes", minion="rover-02")
    assert [(c["name"], c["new"]) for c in by_minion] == [
        ("bash", "5.3"),
        ("rover-agent", "2.10.0"),
    ]
    both = api.get("/api/inventory/changes", key="@packages:rover-agent", minion="rover-02")
    assert both == [upgrade]
    assert len(api.get("/api/inventory/changes")) == 3
    assert [c["minion_id"] for c in api.get("/api/inventory/changes", limit=1)] == ["dock-01"]
    # A minion's History asks for one more than the 500 it shows, to tell whether there are more.
    assert len(api.get("/api/inventory/changes", minion="rover-02", limit=501)) == 2


def test_minion_inventory_lists_every_source(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    seed_agent(api, now)
    failed = "exit 127: not found"
    api.seed(api.ingest.inventory_failed, "rover-01", "rover-cli", failed, at=now, jid=None)
    packages, cli, containers = api.get("/api/minions/rover-01/inventory")["sources"]
    assert [(e["name"], e["value"]) for e in packages["entries"]] == [
        ("bash", "5.2"),
        ("rover-agent", "2.10.0"),
    ]
    assert (packages["source"], packages["kind"], packages["error"], packages["truncated"]) == (
        "packages",
        "package",
        None,
        False,
    )
    times = [when(packages[k]) for k in ("read_at", "first_read_at", "answered_at")]
    assert times == [now - HOUR] * 3
    assert when(packages["entries"][0]["since"]) == now - HOUR
    # A check that failed, and one never read: listed all the same.
    assert (cli["source"], cli["kind"], cli["error"], cli["read_at"], cli["entries"]) == (
        "rover-cli",
        "check",
        failed,
        None,
        [],
    )
    assert containers == {
        "source": "containers",
        "kind": "check",
        "read_at": None,
        "first_read_at": None,
        "answered_at": None,
        "error": None,
        "truncated": False,
        "refused": None,
        "entries": [],
    }
    assert api.client.get("/api/minions/ghost/inventory").status_code == 404
    # A source salt-api won't let brine ask for says why.
    why = "brine's Salt account isn't allowed to run cmd.run_all"
    api.seed(api.ingest.set_state_entry, inv.REFUSED_STATE, "containers", why)
    *_, containers = api.get("/api/minions/rover-01/inventory")["sources"]
    assert (packages["refused"], containers["refused"]) == (None, why)


@pytest.mark.parametrize("key", ["app_version", "os:family", "@", "@packages", "@nope:x", "@nope"])
def test_keys_that_arent_a_package_or_a_check_are_422(
    admin: tuple[Api, FakeSalt], key: str
) -> None:
    api, _ = admin
    for path in ("/api/inventory/values", "/api/inventory/changes"):
        resp = api.client.get(path, params={"key": key})
        assert resp.status_code == 422, path
        assert "isn't a package or a configured check" in resp.json()["detail"]


def fleet_with(api: Api, *columns: str) -> tuple[list[Any], dict[str, Any]]:
    """The fleet with these columns: the columns, and each minion's cells."""
    resp = api.client.get("/api/fleet", params=[("column", c) for c in columns])
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["columns"], {m["id"]: m["columns"] for m in body["minions"]}


def test_fleet_columns_show_values_missing_and_unknown(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    read(api, "rover-01", {"rover-agent": "2.4.1"}, now)
    read(api, "dock-01", {"bash": "5.2"}, now)  # answered without it
    api.seed(api.ingest.inventory_failed, "rover-02", "packages", "locked", at=now, jid=None)
    # Cut short: an entry it doesn't list may be past the cut, so only a listed one is known.
    for mid, images in (("rover-01", {"db": "postgres:16"}), ("rover-02", {"web": "web:1.4"})):
        api.seed(
            api.ingest.inventory_read, mid, "containers", images, at=now, jid=None, truncated=True
        )
    read(api, "dock-01", {"db": "postgres:16"}, now, source="containers")
    read(api, "rover-01", {"": "rover-cli 1.2.0"}, now, source="rover-cli")
    read(api, "dock-01", {}, now, source="rover-cli")  # printed nothing: not there
    # Two keys for the same entry: brine writes the first, a person may type the second.
    keys = ["@packages:rover-agent", "@containers:web", "@rover-cli", "@rover-cli:"]
    columns, cells = fleet_with(api, "app_version", *keys)
    assert columns == [
        {"grain": "app_version", "label": "app_version"},
        {"grain": "@packages:rover-agent", "label": "rover-agent"},
        {"grain": "@containers:web", "label": "web"},
        {"grain": "@rover-cli", "label": "rover-cli"},  # a single value: the check's name
        {"grain": "@rover-cli:", "label": "rover-cli"},
    ]
    # A value, None (answered without it), or no cell at all (unknown). Grain columns are
    # always there.
    assert cells == {
        "dock-01": {
            "app_version": None,
            "@packages:rover-agent": None,
            "@containers:web": None,
            "@rover-cli": None,
            "@rover-cli:": None,
        },
        "rover-01": {
            "app_version": None,
            "@packages:rover-agent": "2.4.1",
            "@rover-cli": "rover-cli 1.2.0",
            "@rover-cli:": "rover-cli 1.2.0",
        },
        "rover-02": {"app_version": None, "@containers:web": "web:1.4"},
        "rover-03": {"app_version": None},
    }
    # The explorer tells versions, missing and unknown apart the same way, and splits the
    # unknown by whether the last answer was an error (rover-02's packages).
    for key in keys:
        d = values(api, key)
        held = {mid: c[key] for mid, c in cells.items() if c.get(key) is not None}
        assert {mid: v["value"] for v in d["values"] for mid in v["minions"]} == held, key
        assert d["missing"] == [mid for mid, c in cells.items() if key in c and c[key] is None]
        unknown = [mid for mid, c in cells.items() if key not in c]
        assert sorted(d["unknown"] + d["failed"]) == unknown, key
        assert d["failed"] == (["rover-02"] if key == "@packages:rover-agent" else []), key


def test_fleet_columns_that_arent_a_package_or_a_check_are_unknown(
    admin: tuple[Api, FakeSalt],
) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    read(api, "rover-01", {"bash": "5.2"}, now)
    # A check since removed from the config: a browser may still have its column saved.
    read(api, "rover-01", {"": "rover-cli 1.2.0"}, now, source="rover-cli")
    columns, cells = fleet_with(api, "@rover-cli", "@containers:web", "@packages", "@", "@:x")
    assert [c["label"] for c in columns] == ["rover-cli", "web", "packages", "@", "@:x"]
    assert cells == {mid: {} for mid in ("dock-01", "rover-01", "rover-02", "rover-03")}


def test_fleet_columns_say_when_each_source_was_read(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    read(api, "rover-01", {"rover-agent": "2.4.1"}, now - HOUR)
    read(api, "rover-01", {"": "rover-cli 1.2.0"}, now, source="rover-cli")
    # Cut short: no time, as what it doesn't list is unknown, not as of then.
    api.seed(
        api.ingest.inventory_read,
        "rover-02",
        "packages",
        {"bash": "5.2"},
        at=now,
        jid=None,
        truncated=True,
    )
    # Only an error: no good read yet.
    api.seed(api.ingest.inventory_failed, "dock-01", "packages", "locked", at=now, jid=None)
    keys = ["app_version", "@packages:rover-agent", "@packages:bash", "@rover-cli", "@gone"]
    resp = api.client.get("/api/fleet", params=[("column", c) for c in keys])
    assert resp.status_code == 200, resp.text
    read_at = {
        m["id"]: {source: when(at) for source, at in m["read_at"].items()}
        for m in resp.json()["minions"]
    }
    # Each source of the @ columns asked for, once; not a grain's, nor a check not configured.
    assert read_at == {
        "dock-01": {"packages": None, "rover-cli": None},
        "rover-01": {"packages": now - HOUR, "rover-cli": now},
        "rover-02": {"packages": None, "rover-cli": None},
        "rover-03": {"packages": None, "rover-cli": None},
    }
    # The minion page goes by the default columns: grains only here.
    assert api.get("/api/minions/rover-01")["read_at"] == {}


def test_default_columns_can_be_packages(tmp_path: Path) -> None:
    columns = (
        "fleet: {columns: [{grain: '@packages:rover-agent'},"
        " {grain: '@packages:bash', label: Shell}]}\n"
    )
    for api, _ in make_api(tmp_path, "admin", columns):
        read(api, "rover-01", {"rover-agent": "2.4.1"}, datetime.now(UTC))
        fleet = api.get("/api/fleet")
        assert fleet["columns"] == [
            {"grain": "@packages:rover-agent", "label": "rover-agent"},
            {"grain": "@packages:bash", "label": "Shell"},
        ]
        rover = next(m for m in fleet["minions"] if m["id"] == "rover-01")
        assert rover["columns"] == {"@packages:rover-agent": "2.4.1", "@packages:bash": None}
        assert api.get("/api/minions/rover-01")["columns"] == rover["columns"]
        assert api.get("/api/minions/rover-02")["columns"] == {}
        # Only accepted minions' entries count: rover-04's key is pending.
        read(api, "rover-04", {"rover-agent": "2.4.1"}, datetime.now(UTC))
        assert api.get("/api/minions/rover-04")["columns"] == {}
        # A configured label wins when the column is asked for.
        asked, _ = fleet_with(api, "@packages:bash")
        assert asked == [{"grain": "@packages:bash", "label": "Shell"}]


def test_settings_show_the_checks_and_the_acl(with_checks: tuple[Api, FakeSalt]) -> None:
    api, _ = with_checks
    api.seed(api.ingest.set_state_entry, inv.REFUSED_STATE, "containers", "not allowed")
    # A check since removed from the config: its last refusal is never cleared, nor shown.
    api.seed(api.ingest.set_state_entry, inv.REFUSED_STATE, "old-check", "not allowed")
    shown = api.get("/api/settings")["inventory"]
    assert shown["refresh_hours"] == 6
    assert shown["checks"] == [
        {"name": "rover-cli", "command": ROVER_CLI},
        {"name": "containers", "command": CONTAINERS},
    ]
    assert shown["acl"] == inv.acl_lines(runtime(api).settings)
    assert "pkg.list_pkgs" in shown["acl"] and shown["acl"].count("cmd.run_all") == 2
    assert shown["refused"] == {"containers": "not allowed"}


def test_settings_without_checks(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    assert api.get("/api/settings")["inventory"] == {
        "refresh_hours": 6,
        "checks": [],
        "acl": "- '*':\n  - pkg.list_pkgs$\n",
        "refused": {},
    }


def test_a_refused_source_is_an_issue(with_checks: tuple[Api, FakeSalt]) -> None:
    api, salt = with_checks
    salt.forbidden |= {"pkg.list_pkgs", "cmd.run_all"}
    sweep(api, datetime.now(UTC))
    api.seed(api.ingest.set_state_entry, inv.REFUSED_STATE, "old-check", "not allowed")
    found = {i["key"]: i for i in api.get("/api/issues") if i["key"].startswith("inventory:")}
    # Not the check since removed from the config.
    assert sorted(found) == ["inventory:containers", "inventory:packages", "inventory:rover-cli"]
    packages = found["inventory:packages"]
    assert (packages["severity"], packages["title"]) == ("warning", "brine can't read packages")
    assert packages["detail"] == (
        "brine's Salt account isn't allowed to run pkg.list_pkgs. "
        "Settings › Packages and checks has the lines to add to brine's Salt account."  # noqa: RUF001
    )
    assert found["inventory:rover-cli"]["title"] == "brine can't read the rover-cli check"
    assert "allowed to run cmd.run_all" in found["inventory:rover-cli"]["detail"]
    # Once asking works again, the issue goes.
    salt.forbidden.clear()
    sweep(api, datetime.now(UTC) + inv.ANSWER_WAIT)
    assert not [i for i in api.get("/api/issues") if i["key"] == "inventory:packages"]


def ask(api: Api, **body: Any) -> Any:
    return api.client.post("/api/inventory/ask", json=body, headers=CSRF)


def test_ask_now_for_everyone_signed_in(tmp_path: Path) -> None:
    for api, salt in make_api(tmp_path, "viewer"):  # it only reads
        fleet = ask(api)
        assert fleet.json() == {"asked": ONLINE, "queued": True, "failed": {}, "reason": None}
        assert salt.calls == []  # queued: the sweep asks them
        throttled = ask(api)
        assert throttled.status_code == 429
        assert throttled.json()["detail"] == "Already reading; try again in a minute."
        assert 0 < int(throttled.headers["Retry-After"]) <= 60
        one = ask(api, minion="rover-01")
        assert one.json() == {"asked": ["rover-01"], "queued": False, "failed": {}, "reason": None}
        throttled = ask(api, minion="rover-01")
        assert throttled.status_code == 429
        assert throttled.json()["detail"] == "Already reading; try again in a few seconds."
        assert 0 < int(throttled.headers["Retry-After"]) <= 10
        offline = ask(api, minion="rover-03").json()
        assert (offline["asked"], offline["reason"]) == ([], "rover-03 isn't online")
        assert ask(api, minion="ghost").status_code == 404
        no_csrf = api.client.post("/api/inventory/ask", json={"minion": "dock-01"})
        assert no_csrf.status_code == 403 and "X-Requested-With" in no_csrf.json()["detail"]
        assert salt.asked("pkg.list_pkgs") == ["rover-01"]


def test_ask_now_says_what_salt_api_did(with_checks: tuple[Api, FakeSalt]) -> None:
    api, salt = with_checks
    salt.start_error = SaltApiUnavailable("can't reach salt-api")
    down = ask(api, minion="rover-01")
    assert down.status_code == 502 and down.json()["detail"] == "salt-api: can't reach salt-api"
    # Nothing went out, so asking again isn't throttled.
    salt.start_error = None
    salt.forbidden |= {"pkg.list_pkgs", "cmd.run_all"}
    refused = ask(api, minion="rover-01")
    assert refused.status_code == 403
    assert "isn't allowed to run pkg.list_pkgs" in refused.json()["detail"]
    assert "external_auth" in refused.json()["detail"]
    # Some sources went out: the others are named.
    salt.forbidden = {"cmd.run_all"}
    partly = ask(api, minion="rover-01")
    assert partly.status_code == 200
    body = partly.json()
    assert (body["asked"], sorted(body["failed"])) == (["rover-01"], ["containers", "rover-cli"])
    assert "isn't allowed to run cmd.run_all" in body["failed"]["rover-cli"]


def test_ask_now_when_presence_is_stale_or_nobody_is_online(admin: tuple[Api, FakeSalt]) -> None:
    api, salt = admin
    now = datetime.now(UTC)
    api.seed(api.ingest.presence, ONLINE, at=now - HOUR, method="events")
    stale = {"asked": [], "queued": False, "failed": {}, "reason": sweeper.STALE}
    assert ask(api).json() == stale
    assert ask(api).json() == stale  # nothing was queued, so not throttled
    assert ask(api, minion="rover-01").json()["reason"] == sweeper.STALE
    assert sweeper.STALE == "brine hasn't checked who's online recently; try again in a minute"
    api.seed(api.ingest.presence, [], at=now, method="events")
    nobody = ask(api).json()
    assert (nobody["queued"], nobody["reason"]) == (False, "no minions are online")
    assert salt.calls == []


# --- comparing with a reference minion ---------------------------------------------------------


def compared(api: Api, reference: str) -> dict[str, tuple[Any, ...]]:
    """Each minion's (read, different, only_reference, only_minion, sources_compared) against
    `reference`."""
    body = api.get("/api/inventory/compare", reference=reference)
    assert body["reference"] == reference
    return {
        r["minion_id"]: (
            r["read"],
            r["different"],
            r["only_reference"],
            r["only_minion"],
            r["sources_compared"],
        )
        for r in body["minions"]
    }


def reference_sources(api: Api, reference: str) -> Any:
    return api.get("/api/inventory/compare", reference=reference)["reference_sources"]


def differences(api: Api, minion: str, reference: str) -> Any:
    return api.get(f"/api/inventory/compare/{minion}", reference=reference)


def seed_golden(api: Api, at: datetime) -> None:
    """rover-01 is the one to compare with: rover-02 is the same, rover-03 has an older agent
    and vim besides, and dock-01 has no agent."""
    read(api, "rover-01", {"agent": "2.4.1", "bash": "5.2"}, at)
    read(api, "rover-02", {"agent": "2.4.1", "bash": "5.2"}, at)
    read(api, "rover-03", {"agent": "2.3.0", "bash": "5.2", "vim": "9"}, at)
    read(api, "dock-01", {"bash": "5.2"}, at)


def test_the_fleet_against_a_reference(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    now = datetime.now(UTC)
    seed_golden(api, now)
    read(api, "rover-04", {"agent": "1.0"}, now)  # pending: not listed
    # Every other accepted minion, by ID: not the reference itself.
    assert compared(api, "rover-01") == {
        "dock-01": (True, 0, 1, 0, ["packages"]),
        "rover-02": (True, 0, 0, 0, ["packages"]),
        "rover-03": (True, 1, 0, 1, ["packages"]),
    }
    assert reference_sources(api, "rover-01") == ["packages"]
    # The other way round, missing and extra swap.
    assert compared(api, "rover-03")["dock-01"] == (True, 0, 2, 0, ["packages"])
    assert compared(api, "dock-01")["rover-03"] == (True, 0, 0, 2, ["packages"])


def test_one_minion_against_a_reference(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    seed_golden(api, datetime.now(UTC))
    pair = differences(api, "rover-03", "rover-01")
    assert (pair["reference"], pair["minion"], pair["sources_compared"]) == (
        "rover-01",
        "rover-03",
        ["packages"],
    )
    assert pair["differences"] == [
        {"source": "packages", "name": "agent", "reference": "2.4.1", "minion": "2.3.0"},
        {"source": "packages", "name": "vim", "reference": None, "minion": "9"},
    ]
    assert differences(api, "dock-01", "rover-01")["differences"] == [
        {"source": "packages", "name": "agent", "reference": "2.4.1", "minion": None}
    ]
    assert differences(api, "rover-02", "rover-01")["differences"] == []


def test_only_sources_both_have_read_whole_are_compared(
    with_checks: tuple[Api, FakeSalt],
) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    read(api, "rover-01", {"bash": "5.2"}, now)
    read(api, "rover-01", {"": "rover-cli 1.2.0"}, now, source="rover-cli")
    read(api, "rover-01", {"web": "web:1.4"}, now, source="containers")
    read(api, "rover-01", {"x": "1"}, now, source="old-check")  # no longer configured
    # rover-02: another bash and rover-cli; its containers answer was cut short.
    read(api, "rover-02", {"bash": "5.3"}, now)
    read(api, "rover-02", {"": "rover-cli 1.1.0"}, now, source="rover-cli")
    cut = {"db": "postgres:16"}
    api.seed(
        api.ingest.inventory_read, "rover-02", "containers", cut, at=now, jid=None, truncated=True
    )
    read(api, "rover-02", {"x": "2"}, now, source="old-check")
    # dock-01: packages failed (never read), containers has one more.
    api.seed(api.ingest.inventory_failed, "dock-01", "packages", "locked", at=now, jid=None)
    read(api, "dock-01", {"web": "web:1.4", "db": "postgres:16"}, now, source="containers")
    # rover-03: never read at all.
    assert compared(api, "rover-01") == {
        "dock-01": (True, 0, 0, 1, ["containers"]),
        "rover-02": (True, 2, 0, 0, ["packages", "rover-cli"]),
        "rover-03": (False, 0, 0, 0, []),
    }
    assert reference_sources(api, "rover-01") == ["packages", "rover-cli", "containers"]
    pair = differences(api, "rover-02", "rover-01")
    assert pair["sources_compared"] == ["packages", "rover-cli"]
    # By source, packages first, then the checks in the config's order.
    assert pair["differences"] == [
        {"source": "packages", "name": "bash", "reference": "5.2", "minion": "5.3"},
        {
            "source": "rover-cli",
            "name": "",
            "reference": "rover-cli 1.2.0",
            "minion": "rover-cli 1.1.0",
        },
    ]
    assert differences(api, "rover-03", "rover-01") == {
        "reference": "rover-01",
        "minion": "rover-03",
        "sources_compared": [],
        "differences": [],
        "same": [],
    }
    # The reference's own answer cut short leaves that source out for everyone.
    later = now + MINUTE
    api.seed(
        api.ingest.inventory_read, "rover-01", "containers", {}, at=later, jid=None, truncated=True
    )
    assert compared(api, "rover-01")["dock-01"] == (False, 0, 0, 0, [])
    assert reference_sources(api, "rover-01") == ["packages", "rover-cli"]


def test_a_reference_check_that_printed_nothing_is_compared(
    with_checks: tuple[Api, FakeSalt],
) -> None:
    api, _ = with_checks
    now = datetime.now(UTC)
    # A whole answer with no entries: the reference doesn't have it, so others' entries are extra.
    read(api, "rover-01", {}, now, source="rover-cli")
    read(api, "rover-02", {"": "rover-cli 1.1.0"}, now, source="rover-cli")
    read(api, "dock-01", {}, now, source="rover-cli")
    rows = compared(api, "rover-01")
    assert rows["rover-02"] == (True, 0, 0, 1, ["rover-cli"])
    assert rows["dock-01"] == (True, 0, 0, 0, ["rover-cli"])
    assert differences(api, "rover-02", "rover-01")["differences"] == [
        {"source": "rover-cli", "name": "", "reference": None, "minion": "rover-cli 1.1.0"}
    ]


def test_a_reference_never_read_is_compared_with_nobody(admin: tuple[Api, FakeSalt]) -> None:
    api, _ = admin
    read(api, "rover-02", {"bash": "5.2"}, datetime.now(UTC))
    assert reference_sources(api, "rover-01") == []
    rows = compared(api, "rover-01")
    assert sorted(rows) == ["dock-01", "rover-02", "rover-03"]
    assert all(row == (False, 0, 0, 0, []) for row in rows.values())


@pytest.mark.parametrize(
    ("path", "reference"),
    [
        ("/api/inventory/compare", "ghost"),
        ("/api/inventory/compare", "rover-04"),  # pending
        ("/api/inventory/compare/rover-02", "ghost"),
        ("/api/inventory/compare/ghost", "rover-01"),
        ("/api/inventory/compare/rover-04", "rover-01"),
    ],
)
def test_comparing_with_a_minion_brine_doesnt_have_is_404(
    admin: tuple[Api, FakeSalt], path: str, reference: str
) -> None:
    api, _ = admin
    assert api.client.get(path, params={"reference": reference}).status_code == 404
