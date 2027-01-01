"""Snapshots, the browser and the desktop, against a real Fibre API (FIBRE_API_KEY, FIBRE_API_URL).
Every sandbox and snapshot made here carries this run's ID and is deleted at the end. The browser test needs
``playwright`` (``pip install playwright``; no browser download: it connects to the sandbox's)."""

import os
import time
from collections.abc import Iterator
from datetime import datetime, timezone

import httpx2
import pytest

from fibre import AsyncSandbox, AsyncSnapshot, FibreError, Sandbox, Snapshot

pytestmark = pytest.mark.skipif(not (os.environ.get("FIBRE_API_KEY") or os.environ.get("FIBRE_TOKEN")), reason="needs FIBRE_API_KEY")

RUN = f"sdk-py-{int(time.time() * 1000)}"
LABELS = {"sdk-test": RUN}
SNAPSHOTS: list[str] = []


@pytest.fixture(scope="module", autouse=True)
def cleanup() -> Iterator[None]:
    yield
    for s in Sandbox.list(labels=LABELS):
        try:
            s.delete()
        except FibreError:
            pass
    for name in SNAPSHOTS:
        try:
            Snapshot.get(name).delete()
        except FibreError:
            pass


def prepare(sbx: Sandbox) -> int:
    """A file and a running program to find again in a copy."""
    sbx.files.write("/work/marker.txt", RUN)
    kept = sbx.spawn(["python3", "-c", "import time\nwhile True: time.sleep(1)"], keep=True)
    assert kept.pid
    return kept.pid


@pytest.mark.parametrize("runtime", ["standard", "vm"])
def test_a_snapshot_starts_copies_with_the_source_s_files_memory_and_running_programs(runtime: str) -> None:
    src = Sandbox.create(runtime=runtime, labels=LABELS, lifetime=1800)  # type: ignore[arg-type]
    pid = prepare(src)
    name = f"{RUN}-{runtime}"
    SNAPSHOTS.append(name)
    snap = src.snapshot(name=name)
    assert snap.name == name
    assert snap.source == src.id
    # answered once taken: copies start from it at once, while it is stored
    assert snap.status == "uploading"
    assert any(t.name == name for t in Snapshot.list())

    copy = Sandbox.create(snapshot=name, labels=LABELS, lifetime=900)
    assert copy.runtime == runtime
    assert copy.files.read("/work/marker.txt") == RUN
    assert copy.run(f"kill -0 {pid} && echo running").stdout == "running\n"
    assert src.run("echo still here").stdout == "still here\n"
    # then stored, with its size and price
    for _ in range(240):
        if snap.refresh().status != "uploading":
            break
        time.sleep(0.5)
    assert snap.status == "ready"
    assert snap.size_bytes and snap.size_bytes > 0
    assert snap.monthly_cost_usd == pytest.approx(snap.size_bytes / 1e9 * 0.1, abs=1e-4)

    copy.delete()
    src.delete()
    Snapshot.get(name).delete()
    SNAPSHOTS.remove(name)


def test_browser_playwright_connects_drives_a_page_and_the_links_are_revoked() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    with Sandbox.create(labels=LABELS, lifetime=900) as sbx:
        links = sbx.browser(ttl=600)
        assert links.cdp_url.startswith(("ws://", "wss://"))
        assert links.live_view_url.startswith(("http://", "https://"))
        assert links.expires_at > datetime.now(timezone.utc)

        with sync_api.sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(links.cdp_url)
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            page.set_content("<title>from the sdk</title><h1 id=h>hello</h1>")
            assert page.title() == "from the sdk"
            assert page.text_content("#h") == "hello"
            browser.close()

            assert httpx2.get(links.live_view_url).status_code == 200
            sbx.close_browser()
            with pytest.raises(Exception):
                p.chromium.connect_over_cdp(links.cdp_url, timeout=10_000).close()


def test_needs_browser_starts_it_with_the_browser_ready_on_vm() -> None:
    with Sandbox.create(needs=["browser"], labels=LABELS, lifetime=600) as sbx:
        assert sbx.runtime == "vm"
        assert sbx.runtime_reason == "needs:browser"
        assert sbx.data.get("browser", {}).get("cdp_url", "").startswith(("ws://", "wss://"))


def test_desktop_a_single_use_link_to_a_desktop_sandbox() -> None:
    with Sandbox.create(needs=["desktop"], labels=LABELS, lifetime=600) as sbx:
        assert sbx.runtime == "vm"
        assert sbx.data.get("desktop_url")
        link = sbx.desktop()
        assert link.url.startswith(("http://", "https://"))
        assert link.expires_in == 300
        assert sbx.run("DISPLAY=:1 scrot -o /tmp/s.png && echo shot").stdout == "shot\n"


def test_computer_the_screen_a_zoom_a_turn_that_stops_and_the_model_makers_formats() -> None:
    with Sandbox.create(needs=["desktop"], labels=LABELS, lifetime=600) as sbx:
        c = sbx.computer
        assert c.screenshot()[1:4] == b"PNG"
        assert c.screen() == {"width": 1280, "height": 800}
        assert int.from_bytes(c.screenshot(region=(0, 0, 200, 100))[16:20], "big") == 200
        c.move(100, 120)
        assert c.cursor() == {"x": 100, "y": 120}
        turn = c.act([{"action": "key", "text": "Escape"}, {"action": "key", "text": "NoSuchKey"}, {"action": "left_click"}], screenshot=True)
        assert [r["ok"] for r in turn["results"]] == [True, False, False]
        assert turn["results"][2]["error"] == "not_executed" and turn["screenshot"]["width"] == 1280
        out = c.anthropic([
            {"type": "tool_use", "id": "t1", "name": "left_click", "toolset_name": "computer", "input": {"coordinate": [640, 400]}},
            {"type": "tool_use", "id": "t2", "name": "left_click", "toolset_name": "computer", "input": {"coordinate": [9999, 1]}},
            {"type": "tool_use", "id": "t3", "name": "screenshot", "toolset_name": "computer", "input": {}},
        ])
        assert out[0]["content"] == [{"type": "text", "text": "OK"}]
        assert out[1]["is_error"] and "outside the 1280x800 screen" in out[1]["content"]
        assert out[2]["content"] == "Not executed: an earlier computer action in this turn failed."
        oa = c.openai({"call_id": "c1", "actions": [{"type": "keypress", "keys": ["CTRL", "A"]}]})
        assert oa["output"]["image_url"].startswith("data:image/png;base64,iVBOR")
        gm = c.gemini([{"type": "function_call", "name": "click", "call_id": "g1", "arguments": {"x": 500, "y": 500}}])
        assert gm[0]["result"][1]["mime_type"] == "image/png"
        assert c.cursor() == {"x": 640, "y": 400}


def test_an_unknown_snapshot_is_a_typed_error() -> None:
    with pytest.raises(FibreError) as e:
        Sandbox.create(snapshot=f"{RUN}-none", labels=LABELS)
    assert e.value.status >= 400


async def test_async_snapshots_take_list_copy_and_delete() -> None:
    name = f"{RUN}-async"
    SNAPSHOTS.append(name)
    async with await AsyncSandbox.create(labels=LABELS, lifetime=900) as src:
        await src.files.write("/work/marker.txt", RUN)
        tpl = await src.snapshot(name=name)
        assert tpl.name == name and tpl.status == "uploading"
        assert name in [t.name for t in await AsyncSnapshot.list()]
        async with await AsyncSandbox.create(snapshot=name, labels=LABELS, lifetime=600) as copy:
            assert await copy.files.read("/work/marker.txt") == RUN
    await (await AsyncSnapshot.get(name)).delete()
    SNAPSHOTS.remove(name)
