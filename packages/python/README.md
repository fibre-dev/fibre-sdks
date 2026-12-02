# fibre-sdk

The Python SDK for [fibre](https://fibre.dev): sandboxes for agents and the code they write. A sandbox is an
isolated Linux machine you start with one call. When nobody uses it, it sleeps with its memory and comes back on the
next call, and every method here works the same whether it is awake or asleep.

```bash
pip install fibre-sdk
```

Set `FIBRE_API_KEY` to your API key.

```python
from fibre import Sandbox

sbx = Sandbox.create()
result = sbx.run("python3 -c 'print(40 + 2)'")
print(result.stdout)  # 42

sbx.delete()
```

Or let a `with` block delete it for you:

```python
with Sandbox.create(lifetime=600) as sbx:
    print(sbx.run("uname -a").stdout)
```

## running commands

```python
# wait for it: its exit code and all of its output, with no time limit unless you give one
r = sbx.run("npm test", cwd="/app", timeout=600)
print(r.exit_code, r.stdout, r.stderr)

# or start it and follow it
build = sbx.spawn("npm run build", cwd="/app")
for chunk in build.output():
    print(chunk.data, end="")  # chunk.stream is "stdout" or "stderr"; chunk.raw has the exact bytes

# a dev server or a database: kept running on its own, across the sandbox's sleep
server = sbx.spawn("npm run dev", cwd="/app", keep=True)

# find a command again later, from anywhere
again = sbx.command(build.id)
again.kill()
```

## files

```python
sbx.files.write("/app/main.py", "print('hello')")
text = sbx.files.read("/app/main.py")
data = sbx.files.read_bytes("/app/data.bin")
entries = sbx.files.list("/app")["entries"]
sbx.files.remove("/app", recursive=True)
```

## finding sandboxes again

```python
sbx = Sandbox.create(labels={"team": "docs"}, lifetime=3600, idle_timeout=300)

same = Sandbox.get(sbx.id)
for s in Sandbox.list(labels={"team": "docs"}):
    print(s.id, s.status)

sbx.update(lifetime=7200)  # deleted two hours from now
sbx.update(lifetime=None)  # no lifetime: kept until you delete it
```

## runtimes

Leave `runtime` out and fibre picks: `standard` for most work, `vm` (a full virtual machine with its own kernel) when
the sandbox needs one. Say what it needs and fibre chooses:

```python
vm = Sandbox.create(needs=["docker"])
print(vm.runtime, vm.runtime_reason)  # vm needs:docker
```

## async

`AsyncSandbox` has the same methods, for `asyncio`:

```python
from fibre import AsyncSandbox

async with await AsyncSandbox.create() as sbx:
    r = await sbx.run("echo hello")
    async for chunk in (await sbx.spawn("make build")).output():
        print(chunk.data, end="")
```

## errors

Every error is a `FibreError` with a stable `code`, the `request_id`, and a `docs_url` that explains it. Catch the
kind you care about:

```python
from fibre import NotFoundError, Sandbox

try:
    Sandbox.get("sbx-0000000000")
except NotFoundError as e:
    print(e.code)  # sandbox_not_found
```

Requests that failed to connect, or met a busy API, are tried again on their own (`max_retries`, 2); creating a
sandbox is safe to retry. A command run with `timeout` that is still running then is stopped, and
`FibreTimeoutError` raised.

## more than one key, or another address

```python
from fibre import Fibre, Sandbox

client = Fibre(api_key="…", base_url="https://api.fibre.dev", timeout=60, max_retries=2)
sbx = Sandbox.create(size="small", client=client)
```

Python 3.11 and later. One dependency, `httpx2`.

## license

MIT
