"""The SDK against a real Fibre API: FIBRE_API_KEY (and FIBRE_API_URL for another address). Every sandbox made here
carries a label with this run's ID and is deleted at the end. Run with ``pytest tests/live``."""

import os
import time
from collections.abc import Iterator

import pytest

from fibre import AsyncFibre, AsyncSandbox, AsyncSecret, AuthenticationError, Fibre, FibreError, FibreTimeoutError, NotFoundError, Sandbox, Secret

pytestmark = pytest.mark.skipif(not (os.environ.get("FIBRE_API_KEY") or os.environ.get("FIBRE_TOKEN")), reason="needs FIBRE_API_KEY")

RUN = f"sdk-py-{int(time.time() * 1000)}"
LABELS = {"sdk-test": RUN}


@pytest.fixture(scope="module")
def sbx() -> Iterator[Sandbox]:
    s = Sandbox.create(labels=LABELS, lifetime=1800)
    yield s
    for left in Sandbox.list(labels=LABELS):
        try:
            left.delete()
        except FibreError:
            pass


def test_creates_a_sandbox(sbx: Sandbox) -> None:
    assert sbx.id.startswith("sbx-") and len(sbx.id) == 14
    assert sbx.status == "running"
    assert sbx.runtime == "standard"
    assert sbx.runtime_reason == "default"
    assert sbx.url.startswith("https://")


def test_runs_a_command_and_returns_its_output_and_exit_code(sbx: Sandbox) -> None:
    r = sbx.run("echo hello; echo careful >&2; exit 3")
    assert (r.exit_code, r.status, r.stdout, r.stderr) == (3, "exited", "hello\n", "careful\n")
    assert sbx.run(["python3", "-c", "print(6 * 7)"]).stdout == "42\n"


def test_runs_a_command_longer_than_30_seconds(sbx: Sandbox) -> None:
    r = sbx.run("sleep 35 && echo done")
    assert (r.exit_code, r.stdout) == (0, "done\n")


def test_stops_a_command_past_its_timeout(sbx: Sandbox) -> None:
    with pytest.raises(FibreTimeoutError) as e:
        sbx.run("sleep 60", timeout=2)
    assert e.value.code == "command_timeout"


def test_spawns_a_command_follows_its_output_finds_it_again_by_id(sbx: Sandbox) -> None:
    cmd = sbx.spawn("for i in 1 2 3; do echo line $i; sleep 1; done")
    assert "".join(c.data for c in cmd.output()) == "line 1\nline 2\nline 3\n"
    assert cmd.status == "exited"
    assert sbx.command(cmd.id).exit_code == 0
    assert any(c.id == cmd.id for c in sbx.commands())


def test_binary_output_comes_back_byte_for_byte(sbx: Sandbox) -> None:
    cmd = sbx.spawn(["python3", "-c", "import sys; sys.stdout.buffer.write(bytes(range(256)))"])
    assert b"".join(c.raw for c in cmd.output()) == bytes(range(256))


def test_writes_to_a_command_s_input(sbx: Sandbox) -> None:
    cmd = sbx.spawn("cat", stdin=True)
    cmd.write("from stdin\n")
    cmd.close_stdin()
    assert cmd.wait().stdout == "from stdin\n"


def test_kills_a_command(sbx: Sandbox) -> None:
    cmd = sbx.spawn(["sleep", "300"])
    assert cmd.kill().status == "killed"


def test_keeps_a_program_running_on_its_own(sbx: Sandbox) -> None:
    cmd = sbx.spawn(["python3", "-m", "http.server", "8000"], keep=True)
    assert cmd.status == "detached"
    assert cmd.pid and cmd.pid > 0
    assert cmd.log and cmd.log.startswith("/")
    assert sbx.run(f"kill -0 {cmd.pid} && echo alive").stdout == "alive\n"


def test_writes_reads_lists_stats_and_removes_files_binary_safe(sbx: Sandbox) -> None:
    blob = bytes(i % 256 for i in range(256 * 64))
    assert sbx.files.write("/work/blob.bin", blob)["size"] == len(blob)
    assert sbx.files.read_bytes("/work/blob.bin") == blob
    sbx.files.write("/work/hello.txt", "hello\n")
    assert sbx.files.read("/work/hello.txt") == "hello\n"
    assert sorted(e["name"] for e in sbx.files.list("/work")["entries"]) == ["blob.bin", "hello.txt"]
    sha = sbx.files.stat("/work/hello.txt", checksum="sha256").get("sha256", "")
    assert len(sha) == 64
    sbx.files.remove("/work", recursive=True)
    with pytest.raises(FibreError) as e:
        sbx.files.read("/work/hello.txt")
    assert e.value.code == "file_not_found"


def test_finds_it_again_by_id_and_by_labels_and_updates_it(sbx: Sandbox) -> None:
    assert Sandbox.get(sbx.id).id == sbx.id
    assert sbx.id in [s.id for s in Sandbox.list(labels=LABELS)]
    before = sbx.expires_at
    assert before is not None
    time.sleep(1.1)
    sbx.update(lifetime=3600, labels={**LABELS, "stage": "review"})
    assert sbx.expires_at is not None and sbx.expires_at > before
    assert sbx.labels["stage"] == "review"
    sbx.update(lifetime=None)
    assert sbx.expires_at is None
    sbx.update(lifetime=1800)


def test_works_the_same_after_the_sandbox_has_slept(sbx: Sandbox) -> None:
    sbx.update(idle_timeout=60)
    t0 = time.monotonic()
    while time.monotonic() - t0 < 240 and sbx.refresh().status != "standby":
        time.sleep(5)
    assert sbx.status == "standby"
    assert sbx.run("echo awake").stdout == "awake\n"
    assert sbx.refresh().status == "running"


def test_runs_on_the_vm_runtime_the_same_way() -> None:
    with Sandbox.create(runtime="vm", labels=LABELS, lifetime=900) as vm:
        assert vm.runtime == "vm"
        assert vm.run("echo from a vm").stdout == "from a vm\n"


def test_answers_errors_as_typed_errors_with_their_code(sbx: Sandbox) -> None:
    with pytest.raises(NotFoundError) as e:
        Sandbox.get("sbx-0000000000")
    assert (e.value.code, e.value.status) == ("sandbox_not_found", 404)
    assert "sandbox_not_found" in (e.value.docs_url or "")
    assert e.value.request_id
    with pytest.raises(FibreError) as refused:
        Sandbox.create(runtime="standard", needs=["docker"], labels=LABELS)
    assert refused.value.code == "needs_vm"
    with pytest.raises(AuthenticationError):
        Sandbox.get(sbx.id, client=Fibre(api_key="not-a-key"))


async def test_async_creates_runs_streams_and_deletes() -> None:
    async with await AsyncSandbox.create(labels=LABELS, lifetime=600) as a:
        assert a.status == "running"
        r = await a.run("echo hello; exit 4")
        assert (r.exit_code, r.stdout) == (4, "hello\n")
        cmd = await a.spawn("for i in 1 2; do echo $i; sleep 1; done")
        assert "".join([c.data async for c in cmd.output()]) == "1\n2\n"
        await a.files.write("/work/x.txt", "x")
        assert await a.files.read("/work/x.txt") == "x"
        assert a.id in [s.id async for s in AsyncSandbox.list(labels=LABELS)]
        gone = a.id
    with pytest.raises(NotFoundError):
        await AsyncSandbox.get(gone)


def test_gives_a_direct_secret_only_where_it_is_named(sbx: Sandbox) -> None:
    name = f"SDK_PY_{int(time.time() * 1000)}"
    value = f"v-{time.time_ns()}"
    with pytest.raises(FibreError) as untold:
        Secret.set(name, value)
    assert untold.value.code == "secret_hosts_required"
    secret = Secret.set(name, value, direct=True)
    assert (secret.mode, secret.protected) == ("direct", False)
    try:
        assert value not in str(secret.data)
        assert name in [s.name for s in Secret.list()]
        assert sbx.run(f"printenv {name} || echo absent").stdout == "absent\n"
        assert sbx.run(f"printenv {name}", secrets=[name]).stdout == f"{value}\n"
        with Sandbox.create(secrets=[name], labels=LABELS, lifetime=600) as named:
            assert named.secrets == [name]
            assert named.run(f"printenv {name}").stdout == f"{value}\n"
        with pytest.raises(NotFoundError) as e:
            Sandbox.create(secrets=[f"{name}_NONE"], labels=LABELS)
        assert e.value.code == "secret_not_found"
    finally:
        secret.delete()


async def test_async_secrets() -> None:
    name = f"SDK_PY_ASYNC_{int(time.time() * 1000)}"
    async with AsyncFibre() as c:  # its own client: each test runs on its own event loop
        secret = await AsyncSecret.set(name, "async-value", direct=True, client=c)
        try:
            async with await AsyncSandbox.create(secrets=[name], labels=LABELS, lifetime=600, client=c) as a:
                assert (await a.run(f"printenv {name}")).stdout == "async-value\n"
        finally:
            await secret.delete()


def test_a_protected_secret_stand_in_inside_value_at_the_service_block_and_unblock() -> None:
    name = f"SDK_PY_P_{int(time.time() * 1000)}"
    value = f"pv{time.time_ns()}"
    secret = Secret.set(name, value, hosts=["httpbin.org"])
    try:
        assert (secret.mode, secret.protected, secret.hosts) == ("protected", True, ["httpbin.org"])
        with Sandbox.create(secrets=[name], labels=LABELS, lifetime=600) as named:
            held = named.run(f"printenv {name}").stdout.strip()
            assert held.startswith("fibre-standin-") and value not in held

            def use() -> str:
                return named.run(f'curl -s -m 20 -o /dev/null -w "%{{http_code}}" -u "user:${name}" https://httpbin.org/basic-auth/user/{value}').stdout.strip()

            assert use() == "200"
            named.block_secret(name)
            assert use() != "200"
            named.unblock_secret(name)
            assert use() == "200"
    finally:
        secret.delete()


def test_a_sandboxs_own_secret_another_name_and_a_file() -> None:
    stamp = int(time.time() * 1000)
    stored, file_value, own = f"SDK_PY_F_{stamp}", f"file-value-{stamp}", f"ownvalue{stamp}abcdefgh"
    secret = Secret.set(stored, file_value, direct=True)
    try:
        with Sandbox.create(
            secrets=[{"secret": stored, "env": "RENAMED"}, {"secret": stored, "file": "/home/user/.config/sdk-test/key"}],
            secret_values=[{"name": "USER_OWN_KEY", "value": own, "hosts": ["httpbin.org"]}],
            labels=LABELS,
            lifetime=600,
        ) as named:
            assert named.run(f'echo "$RENAMED"; printenv {stored} || echo absent').stdout == f"{file_value}\nabsent\n"
            assert named.run("cat /home/user/.config/sdk-test/key; stat -c ' %a' /home/user/.config/sdk-test/key").stdout == f"{file_value} 600\n"
            assert named.run("printenv USER_OWN_KEY").stdout.startswith("fibre-standin-")
            code = named.run(f'curl -s -m 20 -o /dev/null -w "%{{http_code}}" -u "user:$USER_OWN_KEY" https://httpbin.org/basic-auth/user/{own}').stdout.strip()
            assert code == "200"
            assert any(s["name"] == "USER_OWN_KEY" and s["mode"] == "protected" for s in named.list_secrets())
            assert "USER_OWN_KEY" not in [s.name for s in Secret.list()]
    finally:
        secret.delete()


def test_deletes_it(sbx: Sandbox) -> None:
    sbx.delete()
    with pytest.raises(NotFoundError):
        Sandbox.get(sbx.id)
