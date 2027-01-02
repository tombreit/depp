"""Run real Ansible, which every other test mocks.

The playbooks are otherwise only exercised against a real host. These tests
notice a syntax error, such as one in reset.yml, which deletes volume contents,
and they notice when Ansible cannot start at all, for example on a Python
version it does not support. The others check that depp starts the Ansible and
the collections installed with it, whatever else is on the machine, and that
project data in the inventory reaches a task verbatim instead of rendered.
"""

import json
import os
import pwd
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import yaml

import depp
from depp.ansible_common.runner import (
    ANSIBLE_DOC,
    ANSIBLE_PLAYBOOK,
    ansible_env,
    run_ansible_playbook,
)
from tests.playbook_tasks import PACKAGE, all_tasks
from tests.template_render import VHOST_TEMPLATE, VHOST_TEMPLATE_DIR, render_template
from tests.test_expected_renders import LEGACY_VHOST_VARS

PLAYBOOKS = sorted(Path(depp.__file__).parent.glob("ansible_*/*.yml"))
BUNDLED_MODULE = "containers.podman.podman_image"


def run_ansible(command, **kwargs):
    return subprocess.run(
        command,
        env=ansible_env(),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        **kwargs,
    )


def test_playbooks_are_found():
    # An empty glob would otherwise turn the test below into a silent no-op.
    assert PLAYBOOKS


@pytest.mark.parametrize(
    "playbook", PLAYBOOKS, ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_playbook_syntax(playbook):
    result = run_ansible([*ANSIBLE_PLAYBOOK, "--syntax-check", playbook])

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "playbook", PLAYBOOKS, ids=lambda path: f"{path.parent.name}/{path.name}"
)
def test_playbook_finds_python_on_the_host_without_a_warning(playbook):
    for play in yaml.safe_load(playbook.read_text(encoding="utf-8")):
        assert play["vars"]["ansible_python_interpreter"] == "auto_silent"


@pytest.mark.parametrize("variable", ["ANSIBLE_HOME", "ANSIBLE_COLLECTIONS_PATH"])
def test_other_collections_do_not_shadow_the_bundled_ones(
    tmp_path, monkeypatch, variable
):
    monkeypatch.setenv(variable, str(tmp_path))
    # ANSIBLE_HOME is searched as <home>/collections, the other as given.
    root = tmp_path / "collections" if variable == "ANSIBLE_HOME" else tmp_path
    stub = root / "ansible_collections/containers/podman/plugins/modules"
    stub.mkdir(parents=True)
    (stub / "podman_image.py").write_text(
        "DOCUMENTATION = '''\n"
        "module: podman_image\n"
        "short_description: stub\n"
        "description: stub\n"
        "author: stub\n"
        "'''\n"
    )

    result = run_ansible([*ANSIBLE_DOC, "--json", BUNDLED_MODULE])

    assert result.returncode == 0, result.stdout + result.stderr
    filename = json.loads(result.stdout)[BUNDLED_MODULE]["doc"]["filename"]
    assert not filename.startswith(str(tmp_path))


def test_force_color_reaches_ansible(monkeypatch):
    # One switch for depp's lines and Ansible's; Ansible's own wins if set.
    monkeypatch.delenv("ANSIBLE_FORCE_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    assert "ANSIBLE_FORCE_COLOR" not in ansible_env()

    monkeypatch.setenv("FORCE_COLOR", "1")
    assert ansible_env()["ANSIBLE_FORCE_COLOR"] == "1"

    monkeypatch.setenv("ANSIBLE_FORCE_COLOR", "false")
    assert ansible_env()["ANSIBLE_FORCE_COLOR"] == "false"


def run_locally(tmp_path, content, host_vars, **kwargs):
    """Run real Ansible on localhost; return what ``content`` rendered to."""
    out = tmp_path / "out"
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "all",
                    "gather_facts": False,
                    "tasks": [
                        {
                            "ansible.builtin.copy": {
                                "content": content,
                                "dest": str(out),
                                "mode": "0600",
                            }
                        }
                    ],
                }
            ]
        )
    )
    local = {
        "ansible_connection": "local",
        "ansible_python_interpreter": sys.executable,
    }
    result = run_ansible_playbook(
        playbook_path=playbook,
        inventory={"all": {"hosts": {"localhost": {**local, **host_vars}}}},
        **kwargs,
    )
    assert result == 0
    return out.read_text()


def test_values_reach_the_task_verbatim(tmp_path):
    # Ansible renders every string it is given as a template: {{ 6 * 7 }} would
    # become 42, a comment would vanish, and a lookup would run on the control
    # node. depp passes data only: health_path, $DEPP_ACTOR, .env and the like.
    value = "x={{ 6 * 7 }} y={# gone #} z={% raw %}"

    rendered = run_locally(
        tmp_path,
        "{{ host_value }}\n{{ private_value }}\n{{ extra_value }}\n{{ nested[0].key }}",
        {"host_value": value},
        extra_vars={"extra_value": value, "nested": [{"key": value}]},
        private_vars={"private_value": value},
    )

    assert rendered.splitlines() == [value] * 4


def test_strings_stay_strings(tmp_path):
    # Ansible ignores the quotes of a string that is itself tagged !unsafe:
    # `depp rollback --to 0123456` then looked for 42798.
    values = {
        "strings": ["0123456", "1.10", "on", "null", "", "12:30:45", "2026-12-28"],
        "others": [810, True, None],
    }

    rendered = run_locally(
        tmp_path,
        "{{ [host_value, extra_value] | to_json }}",
        {"host_value": values},
        extra_vars={"extra_value": values},
    )

    assert json.loads(rendered) == [values, values]


def test_vars_next_to_the_temporary_directory_are_not_loaded(tmp_path, monkeypatch):
    # Ansible loads host_vars/ and group_vars/ from the inventory's directory,
    # and they win over the inventory. In the shared /tmp, any local user could
    # put them there and run code as the operator.
    shared = tmp_path / "tmp"
    for name in ("host_vars/localhost.yml", "group_vars/all.yml"):
        planted = shared / name
        planted.parent.mkdir(parents=True)
        planted.write_text("host_value: planted\nprivate_value: planted\n")
    monkeypatch.setattr(tempfile, "tempdir", str(shared))

    rendered = run_locally(
        tmp_path,
        "{{ host_value }} {{ private_value }}",
        {"host_value": "depp"},
        extra_vars={},
        private_vars={"private_value": "depp"},
    )

    assert rendered == "depp depp"
    assert sorted(path.name for path in shared.iterdir()) == ["group_vars", "host_vars"]


@pytest.mark.parametrize("name", ["ansible.py", "yaml.py"])
def test_project_files_are_not_imported(tmp_path, name):
    # depp runs inside the project directory, which may be a cloned repo.
    (tmp_path / name).write_text("raise SystemExit('project code ran')\n")

    result = run_ansible([*ANSIBLE_PLAYBOOK, "--version"], cwd=tmp_path)

    assert result.returncode == 0, result.stdout + result.stderr


def test_rsync_transfers_verify_the_host_key():
    # ansible.posix.synchronize defaults to verify_host: false, which runs ssh
    # with StrictHostKeyChecking=no, whatever --host-key-policy says.
    transfers = [
        task["ansible.posix.synchronize"]
        for playbook in PLAYBOOKS
        for task in all_tasks(playbook)
        if "ansible.posix.synchronize" in task
    ]

    assert transfers
    for transfer in transfers:
        assert transfer["verify_host"] is True
        assert transfer["use_ssh_args"] is True


def test_pod_restarts_go_through_the_health_gate():
    # Only ansible_common/tasks/restart_and_check.yml (re)starts the unit, so
    # no playbook can bring the pod back without waiting for the app to serve.
    for playbook in PLAYBOOKS:
        for task in all_tasks(playbook):
            module = task.get("ansible.builtin.systemd_service", {})
            if str(module.get("name")).endswith(".timer"):
                continue  # Podman's update timer, not the pod
            assert module.get("state") not in ("started", "restarted"), playbook


def _conditions_and_delegation(node, when=(), delegated=False):
    """Yield (task, conditions, delegated), with what its blocks pass down."""
    if isinstance(node, list):
        for item in node:
            yield from _conditions_and_delegation(item, when, delegated)
        return
    own = node.get("when", [])
    when = (*when, *([own] if isinstance(own, str) else own))
    delegated = delegated or "delegate_to" in node
    keys = ("tasks", "pre_tasks", "handlers", "block", "rescue", "always")
    if any(key in node for key in ("tasks", "pre_tasks", "block")):
        for key in keys:
            yield from _conditions_and_delegation(node.get(key, []), when, delegated)
    else:
        yield node, when, delegated


def test_delegated_tasks_do_not_depend_on_the_connection():
    # A task delegated to localhost reads ansible_connection from localhost
    # ("local"; depp leaves it unset for SSH). A condition on it skipped the
    # image save in a real deploy while the rest of its block ran.
    task_files = sorted((PACKAGE / "ansible_common" / "tasks").glob("*.yml"))
    for path in [*PLAYBOOKS, *task_files]:
        tasks = _conditions_and_delegation(yaml.safe_load(path.read_text()))
        for task, when, delegated in tasks:
            if delegated:
                assert not any("ansible_connection" in str(c) for c in when), (
                    path.name,
                    task.get("name"),
                )


def test_apache_files_are_put_back_when_apache_rejects_them():
    # A rejected vhost left on disk fails the next Apache restart for every
    # site on the host: depp's Apache files are written only inside the block
    # that backs them up, tests them and puts the previous ones back.
    provision = PACKAGE / "ansible_provisioning" / "provision.yml"
    play = yaml.safe_load(provision.read_text())[0]
    guarded = next(
        task
        for task in play["tasks"]
        if any("apache_conf_path" in str(step) for step in task.get("block", []))
    )
    writers = ("ansible.builtin.template", "ansible.builtin.file")
    apache_files = {"{{ apache_conf_path }}", "{{ apache_enabled_path }}"}

    assert "rescue" in guarded
    for task in all_tasks(provision):
        name = next((name for name in writers if name in task), None)
        module = task.get(name, {})
        target = module.get("dest", module.get("path"))
        if target in apache_files and module.get("state") != "absent":
            assert task in guarded["block"], task["name"]
            if name != "ansible.builtin.file":
                assert module["backup"] is True, task["name"]
                assert task["register"] in str(guarded["rescue"][0])
    configtest = [step.get("ansible.builtin.command", {}) for step in guarded["block"]]
    assert {"cmd": "apachectl configtest"} in configtest


def test_vhost_snippet_reaches_the_vhost_unchanged(tmp_path):
    # Ansible must not evaluate what looks like one of its expressions.
    text = '# café {% raw %}\nHeader set X-Test "{{ inventory_hostname }}"\n'
    vhost = tmp_path / "vhost"
    template = {"src": str(VHOST_TEMPLATE_DIR / VHOST_TEMPLATE), "dest": str(vhost)}
    tasks = [{"ansible.builtin.template": template}]
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(
        yaml.safe_dump([{"hosts": "all", "gather_facts": False, "tasks": tasks}])
    )
    variables = {**LEGACY_VHOST_VARS, "vhost_snippet": text}
    del variables["inventory_hostname"]

    rc = run_ansible_playbook(
        playbook_path=playbook,
        inventory={
            "all": {"hosts": {"app.example.com": {"ansible_connection": "local"}}}
        },
        extra_vars=variables,
    )

    assert rc == 0
    assert f"vhost.snippet.conf ---\n{text}\n    # --- end of" in vhost.read_text()


def run_provision_tasks(tmp_path, capfd, names, **variables):
    """Run the named tasks of provision.yml on localhost, with its vars."""
    source = (PACKAGE / "ansible_provisioning" / "provision.yml").read_text()
    # The host's Apache directory, out of reach here, is one below tmp_path.
    source = source.replace("/etc/apache2/", f"{tmp_path}/apache2/")
    (play,) = yaml.safe_load(source)
    play["tasks"] = [task for task in play["tasks"] if task["name"] in names]
    assert len(play["tasks"]) == len(names)
    for key in ("pre_tasks", "handlers", "become"):
        del play[key]
    playbook = tmp_path / "provision.yml"
    playbook.write_text(yaml.safe_dump([play]))
    rc = run_ansible_playbook(
        playbook_path=playbook,
        inventory={
            "all": {"hosts": {"app.example.com": {"ansible_connection": "local"}}}
        },
        extra_vars=variables,
    )
    return rc, " ".join(capfd.readouterr().out.split())


@pytest.mark.parametrize(
    ("facts", "cpus", "limits"),
    [
        ({}, 1.5, r"50% of \d+GB memory, 1.5 of \d+ CPUs"),  # This machine's own.
        (
            {"memtotal_mb": 7941, "processor_nproc": 4},
            1,
            "50% of 8GB memory, 1 of 4 CPUs",
        ),
        ({"memtotal_mb": 7941}, None, "50% of 8GB memory"),
    ],
)
def test_the_summary_names_the_limits_and_what_the_host_has(
    tmp_path, capfd, facts, cpus, limits
):
    # systemd's own "100%" for one CPU looks like no limit.
    rc, out = run_provision_tasks(
        tmp_path,
        capfd,
        ["Display host preparation summary"],
        limit_memory="50%",
        limit_cpus=cpus,
        pod_host_port=8100,
        **({"ansible_facts": facts} if facts else {}),
    )

    assert rc == 0, out
    assert re.search(rf"Limits: {limits} The pod's port", out), out


@pytest.mark.parametrize(
    ("user", "refused"), [("depp-no-such-user", True), ("root", False)]
)
def test_provision_refuses_a_second_user_for_a_site(tmp_path, capfd, user, refused):
    # The pod and its volumes would stay behind in the first one's home. root
    # stands in for the site's user, as every machine has it.
    rc, out = run_provision_tasks(
        tmp_path,
        capfd,
        [
            "Look for the deployment user of {{ inventory_hostname }}",
            "Refuse a second deployment user for the same site",
        ],
        deploy_user=user,
        deploy_user_comment=pwd.getpwnam("root").pw_gecos,
    )

    assert (rc != 0) is refused, out
    assert ("deployment user 'root' but depp.toml now names" in out) is refused


@pytest.mark.parametrize(
    ("user", "refused"), [("root", True), ("depp-no-such-user", False)]
)
def test_provision_refuses_an_existing_account(tmp_path, capfd, user, refused):
    # It would lock the password of root, or of the administrator's account.
    rc, out = run_provision_tasks(
        tmp_path,
        capfd,
        [
            "Look for an existing account {{ deploy_user_name }}",
            "Refuse to take over an account that is not this site's",
        ],
        deploy_user=user,
    )

    assert (rc != 0) is refused, out
    adopt = "usermod -c 'Deployment user for app.example.com' root"
    assert (adopt in out) is refused


@pytest.mark.parametrize(
    ("port", "old_vhost", "refused"),
    [
        (8100, None, True),
        # depp 0.0.1 wrote no Define.
        (8100, '    ProxyPass / "http://127.0.0.1:8100/"\n', True),
        (810, None, False),
    ],
)
def test_provision_refuses_a_port_another_site_uses(
    tmp_path, capfd, port, old_vhost, refused
):
    sites = tmp_path / "apache2" / "sites-available"
    sites.mkdir(parents=True)
    variables = {**LEGACY_VHOST_VARS, "pod_host_port": 8100}
    vhost = render_template(VHOST_TEMPLATE_DIR, VHOST_TEMPLATE, variables)
    (sites / "other.example.com.conf").write_text(old_vhost or vhost)
    (sites / "latin1.conf").write_bytes(b"# caf\xe9\n")
    # The site's own vhost, from an earlier run, is no other site.
    (sites / "app.example.com.conf").write_text(vhost.replace("8100", str(port)))

    rc, out = run_provision_tasks(
        tmp_path,
        capfd,
        [
            "Look for another site that proxies to port {{ pod_host_port }}",
            "Refuse a port that another site uses",
        ],
        pod_host_port=port,
    )

    assert (rc != 0) is refused, out
    assert (f"site on this host: {sites}/other.example.com.conf." in out) is refused
    assert ("a2dissite" in out) is refused


@pytest.mark.parametrize("other_site", [True, False])
def test_provision_removes_the_old_copy_of_vhost_snippet(tmp_path, capfd, other_site):
    old = tmp_path / "apache2" / "depp"
    old.mkdir(parents=True)
    (old / "app.example.com.vhost.conf").touch()
    other = old / "other.example.com.vhost.conf"
    if other_site:
        # Its vhost still includes this file, until it is provisioned again.
        other.touch()

    rc, out = run_provision_tasks(
        tmp_path,
        capfd,
        [
            "Remove the separate copy of the project's snippet: "
            "{{ apache_old_snippet_path }}",
            "Remove the directory of these copies when no site uses it any more",
        ],
    )

    assert rc == 0, out
    assert old.exists() is other_site
    assert not other_site or list(old.iterdir()) == [other]


def test_provision_waits_for_the_certificate_after_the_reload():
    # mod_md requests a new site's certificate only after Apache has read its
    # vhost, so a wait before the reload would time out on every first
    # provision. The store is looked at before the reload, which activates a
    # certificate already waiting in staging/.
    provision = PACKAGE / "ansible_provisioning" / "provision.yml"
    play = yaml.safe_load(provision.read_text())[0]
    tasks = play["tasks"]

    def position(module):
        return next(
            index
            for index, task in enumerate(tasks)
            if "md_store_dir" in str(task.get(module, {}).get("path", ""))
        )

    look = position("ansible.builtin.stat")
    wait = position("ansible.builtin.wait_for")
    flushes = [
        index
        for index, task in enumerate(tasks)
        if task.get("ansible.builtin.meta") == "flush_handlers"
    ]
    assert any(look < flush < wait for flush in flushes)
    handlers = {handler["name"] for handler in play["handlers"]}
    assert tasks[look]["notify"] in handlers
    assert tasks[wait]["notify"] in handlers


DEPP_WITH_A_SLOW_TASK = """
import signal
import sys
from argparse import Namespace
from pathlib import Path

from depp import cli
from depp.ansible_common.runner import run_ansible_playbook

# Ignored when the tests run in the background of a shell script, or under nohup.
signal.signal(signal.SIGINT, signal.default_int_handler)
signal.signal(signal.SIGHUP, signal.SIG_DFL)
playbook, pid_file = sys.argv[1:]
host = {"ansible_connection": "local", "ansible_python_interpreter": sys.executable}
cli.parse_args = lambda: Namespace(
    handler=lambda _args: run_ansible_playbook(
        Path(playbook), {"all": {"hosts": {"localhost": host}}}, {"pid_file": pid_file}
    )
)
cli.main()
"""


@pytest.mark.parametrize(
    ("send", "name", "status"),
    [
        (os.kill, "SIGTERM", 143),
        (os.killpg, "SIGTERM", 143),
        (os.kill, "SIGINT", 130),
        (os.killpg, "SIGINT", 130),
        (os.kill, "SIGHUP", 129),
    ],
)
def test_an_interrupted_depp_stops_ansible_and_leaves_no_files(
    tmp_path, tmp_path_factory, send, name, status
):
    # Some CI systems signal depp alone when a job is cancelled: Ansible would go on
    # with the deploy, and the .env values would stay on the runner. A terminal
    # signals both, and Ansible may then end before it has cleaned up.
    pid_file = tmp_path / "pid"
    playbook = tmp_path / "playbook.yml"
    playbook.write_text(
        "- hosts: all\n  gather_facts: false\n  tasks:\n"
        "    - ansible.builtin.shell: echo $$ > {{ pid_file }}; exec sleep 60\n"
    )
    # Not in tmp_path, whose name is long: Ansible opens a socket in TMPDIR. Python 3.13
    # counts its path four characters too short, and fails instead of taking /tmp.
    temp = tmp_path_factory.mktemp("tmp")
    process = subprocess.Popen(
        [sys.executable, "-c", DEPP_WITH_A_SLOW_TASK, playbook, pid_file],
        env={**os.environ, "TMPDIR": str(temp)},
        start_new_session=True,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text().strip()):
            assert process.poll() is None, process.stderr.read()
            assert time.monotonic() < deadline
            time.sleep(0.05)
        assert list(temp.glob("depp-vars-*/ansible-local-*"))

        send(process.pid, getattr(signal, name))
        _out, err = process.communicate(timeout=20)
    finally:
        process.kill()

    assert process.returncode == status
    assert "Interrupted." in err
    assert not list(temp.glob("depp-vars-*"))
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)
