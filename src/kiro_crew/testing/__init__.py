"""Test utilities for KiroCrew consumers.

Everything under ``kiro_crew.testing`` is intended for downstream test
suites that want to exercise code against a populated ``$KIROCREW_HOME``
without hand-rolling setup. The module is in the runtime wheel (not
``dev_requirements``), so a third-party package that installs Kiro Crew can
use it immediately. Kiro Crew is not on PyPI, and a different project holds
the ``kirocrew`` name there: install from the release channel's index with uv
(as the first index), or from the signed wheel URL with ``#sha256=``, as the
install guide says.

Public entry points:

- :mod:`kiro_crew.testing.fixtures` — ``seeded_home`` plain context manager
  and ``seeded_home_fixture`` pytest fixture for setting up an isolated
  ``$KIROCREW_HOME`` from a named fixture.
- :mod:`kiro_crew.testing.harness` — ``spawn_feature_gateway`` context
  manager that spins up an isolated, headless gateway from the workspace
  source tree (compose with ``--test-mode`` / ``--json-ready``); yields a
  ``GatewayHandle`` with the dashboard URL and tears down on exit.
- :mod:`kiro_crew.testing.channel_fixtures` — vendor-API fixtures carrying
  provenance (``live_probe`` / ``vendor_doc`` / ``assumed``), plus
  ``shape_of`` / ``assert_same_shape`` for comparing a live response against
  a recorded one by key/type skeleton. Import it directly; the fixtures root
  is always caller-supplied.
- :mod:`kiro_crew.testing.fake_channel_wire` — ``FakeWireSession`` /
  ``FakeWireWebSocket``, drop-in stand-ins for the ``aiohttp`` session a
  messaging-channel client owns. Assign one onto ``client._session`` and the
  real client, transport, dispatcher, pipeline and renderer all run against
  pinned vendor request/response shapes with no credentials or network.
- :mod:`kiro_crew.testing.links` — ``make_dir_link``, which stages a directory
  link as a junction on Windows (no privilege needed) and a symlink elsewhere.
- :mod:`kiro_crew.testing.scripted_replies` — the reply-script format the fake
  ACP backend reads from ``KIROCREW_FAKE_ACP_SCRIPT``, so a test decides what
  the model says (``docs/scripted-test-model.md``).

Import submodules directly (``from kiro_crew.testing.fixtures import ...``,
``from kiro_crew.testing.harness import ...``); no top-level re-exports,
so the package namespace stays pytest-free for non-pytest consumers.

This package imports none of its submodules. The harness alone pulls in about
350 ``kiro_crew`` modules (config, security, sandbox, aiohttp), which a consumer
that wants only ``clock``, ``ids`` or ``wait`` must not pay for. A dotted
``unittest.mock.patch("kiro_crew.testing.harness.TERMINATE_GRACE_SECONDS")``
still works: it resolves its target with ``pkgutil.resolve_name``, which imports
the submodule.
"""
