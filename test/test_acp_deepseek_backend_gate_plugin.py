"""The DeepSeek Harness's gate plugin run under Node on dsh 0.3's Cordis 4.2 context.

Its own module because its one test starts a real ``node`` child, so that child never
shares a module with another test's real child.
"""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess

import pytest

# A Cordis 4.2 plugin context as the gate plugin meets it on dsh 0.3: the root
# context only under ``Context.root``, a ``root`` property read refused, and the
# tool presentation answered by ``tools.selectRoot()``. Each ``<root class> <marker>``
# pair after the plugin URL is one ``apply``, with the marker path set just before it.
_DSH_0_3_PLUGIN_RIG = r"""
const [plugin, ...cases] = process.argv.slice(1);
const { apply } = await import(plugin);
process.env.KIROCREW_DSH_GATE_SESSION = "n1";
for (let i = 0; i < cases.length; i += 2) {
  const [rootClass, marker] = cases.slice(i, i + 2);
  process.env.KIROCREW_DSH_GATE_MARKER = marker;
  const Root = { [rootClass]: class {} }[rootClass];
  const target = {
    [Symbol.for("cordis.root")]: { events: { _hooks: { "approval/request": [] } } },
    tools: { selectRoot: () => new Root() },
    approval: { config: { policy: "ask" } },
    appReady: { onReady: (listener) => listener() },
    subprocess: { spawn: () => { throw new Error("no child in this rig"); } },
    on: () => {},
    get: () => undefined,
  };
  apply(new Proxy(target, {
    get(t, prop, receiver) {
      if (typeof prop === "string" && !(prop in t)) {
        throw new Error(`cannot get property "${prop}" without inject`);
      }
      return Reflect.get(t, prop, receiver);
    },
  }));
}
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="no node on this host")
def test_on_dsh_0_3_the_plugin_reads_the_root_registry(tmp_path) -> None:
    """dsh 0.3 composes a root tool registry, on Cordis 4.2, which refuses ``ctx.root``.

    The plugin publishes its marker there, reporting ``native`` only for a
    ``NativeToolRegistry`` root.
    """
    from kiro_crew.acp import client as client_module
    from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

    plugin = pathlib.Path(client_module.deepseek_gate_extension_path()).as_uri()
    markers = {
        root_class: tmp_path / f"{root_class}.json"
        for root_class in ("NativeToolRegistry", "PtcToolRegistry")
    }
    cases = [str(arg) for root_class, marker in markers.items() for arg in (root_class, marker)]
    run = subprocess.run(
        [
            # Absolute: ``cwd`` below moves the child.
            os.path.abspath(str(shutil.which("node"))),
            "--input-type=module",
            "-e",
            _DSH_0_3_PLUGIN_RIG,
            plugin,
            *cases,
        ],
        cwd=tmp_path,
        # Only Windows' SYSTEMROOT, which Node needs to start: an inherited
        # NODE_V8_COVERAGE or NODE_OPTIONS would make the child write outside tmp_path.
        env={name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    reported = {}
    for root_class, marker in markers.items():
        assert marker.is_file(), run.stderr
        published = json.loads(marker.read_text(encoding="utf-8"))
        assert published["approval"] == {"answerers": [], "policy": "ask"}
        reported[root_class] = published["tools"]
    assert reported == {
        "NativeToolRegistry": {"mode": "native"},
        "PtcToolRegistry": {"mode": "registry:PtcToolRegistry"},
    }
