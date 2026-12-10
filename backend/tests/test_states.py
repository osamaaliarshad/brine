from app.states import parse_state_return

STATE_OUTPUT = {
    "file_|-/etc/motd_|-/etc/motd_|-managed": {
        "result": True,
        "comment": "File /etc/motd updated",
        "name": "/etc/motd",
        "changes": {"diff": "..."},
        "__sls__": "motd",
        "__run_num__": 1,
        "duration": 11.1,
        "__id__": "/etc/motd",
    },
    "pkg_|-curl_|-curl_|-installed": {
        "result": False,
        "comment": "No such package",
        "name": "curl",
        "changes": {},
        "__sls__": "base",
        "__run_num__": 0,
        "duration": 2,
    },
    "cmd_|-check_|-true_|-run": {
        "result": None,
        "comment": "Would run",
        "name": "true",
        "changes": {},
        "__run_num__": 2,
    },
}


def test_parses_states_in_run_order() -> None:
    states = parse_state_return(STATE_OUTPUT)
    assert states is not None
    assert [s.id for s in states] == ["curl", "/etc/motd", "check"]
    curl, motd, check = states
    assert (curl.function, curl.result, curl.changed, curl.sls) == (
        "pkg.installed",
        False,
        False,
        "base",
    )
    assert (motd.function, motd.result, motd.changed, motd.duration_ms) == (
        "file.managed",
        True,
        True,
        11.1,
    )
    assert check.result is None and check.duration_ms is None


def test_compile_errors_become_a_failed_state() -> None:
    states = parse_state_return(["Rendering SLS 'base:motd' failed: bad yaml"])
    assert states is not None and len(states) == 1
    assert states[0].result is False and "bad yaml" in states[0].comment


def test_non_state_output_is_none() -> None:
    assert parse_state_return(True) is None
    assert parse_state_return({}) is None
    assert parse_state_return({"os": "Debian"}) is None
    assert parse_state_return({"a_|-b_|-c_|-d": "not a dict"}) is None


# Rows of a real `state.apply aqua test=True` on lemon: Salt says what would change in `changes`
# (a new file, a command), or only in `comment`, with `changes` empty.
CONF = "/etc/NetworkManager/conf.d/99-wifi-powersave-off.conf"
LEMON_DRY_RUN = {
    f"file_|-aqua-wifi-powersave-conf_|-{CONF}_|-managed": {
        "result": None,
        "changes": {"newfile": CONF},
        "comment": f"The file {CONF} is set to be changed\nNote: No changes made, actual changes"
        " may\nbe different due to other states.",
        "__id__": "aqua-wifi-powersave-conf",
        "name": CONF,
        "__sls__": "aqua.wifi_powersave",
        "__run_num__": 0,
    },
    "cmd_|-aqua-apt-update_|-apt-get update -q_|-run": {
        "result": None,
        "changes": {"cmd": "apt-get update -q"},
        "comment": 'Command "apt-get update -q" would have been executed',
        "__id__": "aqua-apt-update",
        "name": "apt-get update -q",
        "__sls__": "aqua.apt",
        "__run_num__": 1,
    },
    "pip_|-aqua-jtop_|-jetson-stats_|-installed": {
        "result": None,
        "changes": {},
        "comment": "Python package jetson-stats is set to be installed",
        "__id__": "aqua-jtop",
        "name": "jetson-stats",
        "__sls__": "aqua.utilities",
        "__run_num__": 2,
    },
    "group_|-aqua-docker_|-docker_|-present": {
        "result": None,
        "changes": {},
        "comment": "The following group attributes are set to be changed:\naddusers: ['thaumas']\n",
        "__id__": "aqua-docker",
        "name": "docker",
        "__sls__": "aqua.docker",
        "__run_num__": 3,
    },
}


def test_a_dry_run_keeps_what_would_change() -> None:
    states = parse_state_return(LEMON_DRY_RUN)
    assert states is not None
    rows = [(s.id, s.function, s.name, s.result, s.changes) for s in states]
    assert rows == [
        ("aqua-wifi-powersave-conf", "file.managed", CONF, None, {"newfile": CONF}),
        ("aqua-apt-update", "cmd.run", "apt-get update -q", None, {"cmd": "apt-get update -q"}),
        ("aqua-jtop", "pip.installed", "jetson-stats", None, {}),
        ("aqua-docker", "group.present", "docker", None, {}),
    ]
    assert states[3].comment.startswith("The following group attributes are set to be changed:\n")
