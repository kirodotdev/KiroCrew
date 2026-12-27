"""The core registration seams in :mod:`kiro_crew.apps.seams`.

The registry is process-global, so every test that changes it does so through
``monkeypatch`` on ``seams._providers`` and the change is undone afterwards.
"""

from __future__ import annotations

import asyncio
import sys
import threading

import pytest

from kiro_crew.apps import seams

#: A stand-in built-in package that ships a ``seams.py``. No shipped app does.
_SEAMED = "seamed_stand_in"
_SEAMED_ID = "seamed-stand-in"
_BUILTIN_SEAMS = f"""
from kiro_crew.apps import seams


class _Policy:
    async def resolve_consent_target(self):
        return ("wheel", "r")


seams.register(seams.SEAM_AWS_ACCOUNT_POLICY, "{_SEAMED_ID}", _Policy())
"""


@pytest.fixture()
def registry(monkeypatch):
    """The real registry with the shipped providers loaded, restored after the test."""
    seams.provider(seams.SEAM_CREW_RUNTIME)
    monkeypatch.setattr(seams, "_providers", dict(seams._providers))
    monkeypatch.setattr(seams, "_builtin_providers", dict(seams._builtin_providers))
    return seams._providers


@pytest.fixture()
def unloaded_registry(monkeypatch, tmp_path):
    """An empty registry whose next lookup imports the one built-in seams module there is:
    the stand-in package's, planted beside the shipped ones."""
    from kiro_crew.apps import builtins

    seams.provider(seams.SEAM_CREW_RUNTIME)  # the real load runs before the copies are taken
    root = tmp_path / "builtins"
    package = root / _SEAMED
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "seams.py").write_text(_BUILTIN_SEAMS, encoding="utf-8")
    monkeypatch.setattr(builtins, "__file__", str(root / "__init__.py"))
    monkeypatch.setattr(builtins, "__path__", [str(root)])
    monkeypatch.setattr(builtins, "BUILTIN_NAMES", [_SEAMED])
    monkeypatch.setattr(seams, "_builtins_loaded", False)
    monkeypatch.setattr(seams, "_providers", {})
    monkeypatch.setattr(seams, "_builtin_providers", {})
    monkeypatch.setattr(seams, "_worker_slot_modes", {})
    yield
    module = f"{builtins.__name__}.{_SEAMED}"
    for key in [k for k in sys.modules if k == module or k.startswith(module + ".")]:
        del sys.modules[key]  # flake-ok: only the stand-in package this fixture planted
    vars(builtins).pop(_SEAMED, None)


class TestTheRegistry:
    def test_a_seam_nobody_provides_answers_none(self, registry):
        assert seams.provider("no-such-seam") is None

    def test_a_registered_provider_answers(self, registry):
        marker = object()
        seams.register("probe", "app-a", marker)
        assert seams.provider("probe") is marker

    def test_the_same_app_may_replace_its_own_provider(self, registry):
        seams.register("probe", "app-a", 1)
        seams.register("probe", "app-a", 2)
        assert seams.provider("probe") == 2

    def test_a_second_app_is_refused(self, registry):
        seams.register("probe", "app-a", 1)
        with pytest.raises(ValueError, match="already provided by app 'app-a'"):
            seams.register("probe", "app-b", 2)
        assert seams.provider("probe") == 1

    def test_registering_never_waits_on_the_builtin_load(self, registry):
        """A provider module imported on another thread registers while the load runs.

        The load holds its own lock across the import, and :func:`seams.register`
        must not need it, or that thread and the loading one would deadlock.
        """
        done = threading.Event()

        def register_elsewhere():
            seams.register("probe", "app-a", 1)
            done.set()

        with seams._load_lock:
            worker = threading.Thread(target=register_elsewhere, daemon=True)
            worker.start()
            assert done.wait(timeout=30), "register() blocked on the builtin-load lock"
        worker.join(timeout=30)
        assert seams.provider("probe") == 1


_COPY_HOOKS = """
from kiro_crew.apps import seams


class _Policy:
    async def resolve_consent_target(self):
        from . import accounts

        return await accounts.resolve_consent_target()


async def on_startup(ctx):
    seams.register(seams.SEAM_AWS_ACCOUNT_POLICY, "seamed-stand-in", _Policy())
"""

_COPY_ACCOUNTS = """
async def resolve_consent_target():
    return ("copy-profile", "copy-region")
"""


def _module_of_the_policy() -> str:
    """The module the provider that answers the account policy seam was defined in."""
    return type(seams.aws_account_policy()).__module__


class TestAnInstalledCopyOfABuiltin:
    """An adopted former built-in registers in place of the builtin's provider from ``on_startup``.

    Its provider imports the copy's own modules at call time, so once a disable,
    update or uninstall unloads them it cannot answer, while the builtin's
    provider it stands in for answers whether or not the app is enabled.
    """

    def test_unloading_the_copy_hands_the_seam_back_to_the_builtin(
        self, unloaded_registry, monkeypatch, tmp_path
    ):
        from kiro_crew.apps import module_loader

        monkeypatch.setattr("kiro_crew.apps.execution.third_party_execution_allowed", lambda: True)
        assert seams.aws_account_policy() is not None, "the stand-in registered nothing"
        app_dir = tmp_path / _SEAMED_ID
        (app_dir / "backend").mkdir(parents=True)
        (app_dir / "backend" / "__init__.py").write_text("", encoding="utf-8")
        (app_dir / "backend" / "hooks.py").write_text(_COPY_HOOKS, encoding="utf-8")
        (app_dir / "backend" / "accounts.py").write_text(_COPY_ACCOUNTS, encoding="utf-8")
        try:
            on_startup = module_loader.load_app_module(
                _SEAMED_ID, app_dir, "backend.hooks:on_startup"
            )
            asyncio.run(on_startup(None))
            policy = seams.aws_account_policy()
            assert policy is not None
            assert asyncio.run(policy.resolve_consent_target()) == ("copy-profile", "copy-region")
        finally:
            module_loader.unload_app_modules(_SEAMED_ID)

        policy = seams.aws_account_policy()
        assert policy is not None
        assert asyncio.run(policy.resolve_consent_target()) == ("wheel", "r")

    def test_a_copy_that_registers_before_the_first_lookup_keeps_the_seam(self, unloaded_registry):
        copy = object()
        seams.register(seams.SEAM_AWS_ACCOUNT_POLICY, _SEAMED_ID, copy)
        assert seams.aws_account_policy() is copy, "the builtin load replaced the copy"
        seams.release_app(_SEAMED_ID)
        assert _module_of_the_policy() == f"kiro_crew.apps.builtins.{_SEAMED}.seams"

    def test_a_copy_unloaded_before_the_first_lookup_hands_the_seam_back(self, unloaded_registry):
        seams.register(seams.SEAM_AWS_ACCOUNT_POLICY, _SEAMED_ID, object())
        seams.release_app(_SEAMED_ID)
        assert _module_of_the_policy() == f"kiro_crew.apps.builtins.{_SEAMED}.seams"

    def test_a_seam_no_builtin_provides_stays_with_its_app(self, registry):
        marker = object()
        seams.register("probe", "app-a", marker)
        seams.release_app("app-a")
        assert seams.provider("probe") is marker

    def test_the_builtins_own_provider_and_other_apps_are_untouched(self, unloaded_registry):
        assert seams.aws_account_policy() is not None, "the stand-in registered nothing"
        before = dict(seams._providers)
        seams.register("probe", "app-b", 1)
        seams.release_app(_SEAMED_ID)
        assert {k: v for k, v in seams._providers.items() if k != "probe"} == before
        assert seams.provider("probe") == 1

    def test_the_load_records_every_provider_it_registers(self, unloaded_registry):
        """Each builtin's provider is kept for a hand-back."""
        seams.provider(seams.SEAM_CREW_RUNTIME)
        assert seams._providers, "no builtin registered a seam"
        assert seams._builtin_providers == seams._providers


@pytest.fixture()
def slot_modes(monkeypatch):
    """The real worker slot modes with the shipped builtins loaded, restored after the test."""
    seams.worker_slot_modes()
    monkeypatch.setattr(seams, "_worker_slot_modes", dict(seams._worker_slot_modes))
    return seams._worker_slot_modes


class TestWorkerSlotModes:
    """The one seam every app may fill: each app registers its own id as a slot mode."""

    def test_each_app_registers_its_own_mode_in_order(self, slot_modes):
        slot_modes.clear()
        seams.register_worker_slot_mode("zeta-app")
        seams.register_worker_slot_mode("alpha-app")
        assert seams.worker_slot_modes() == ("zeta-app", "alpha-app")

    def test_registering_again_is_a_no_op(self, slot_modes):
        slot_modes.clear()
        seams.register_worker_slot_mode("some-app")
        seams.register_worker_slot_mode("some-app")
        assert seams.worker_slot_modes() == ("some-app",)

    def test_no_registration_means_no_worker_mode(self, slot_modes):
        slot_modes.clear()
        assert seams.worker_slot_modes() == ()

    def test_a_non_string_id_is_refused(self, slot_modes):
        with pytest.raises(ValueError, match="must be a str"):
            seams.register_worker_slot_mode(("some-app",))  # type: ignore[arg-type]

    def test_the_chat_create_paths_read_the_seam(self):
        from kiro_crew.dashboard import chat_handlers

        assert chat_handlers._CREATABLE_MODES == ("", *seams.worker_slot_modes())


class TestCoreCallersWithNoProvider:
    """What each core caller does when no app provides its seam."""

    def test_the_consent_card_names_the_default_chain(self, registry):
        from kiro_crew import aws_consent
        from kiro_crew.dashboard.handlers import aws_consent as consent_handlers
        from kiro_crew.deploy import profiles as deploy_profiles

        registry.pop(seams.SEAM_AWS_ACCOUNT_POLICY, None)
        target = asyncio.run(consent_handlers._effective_target(aws_consent.SERVICE_S3))
        assert target == ("", deploy_profiles.DEFAULT_REGION)

    @pytest.mark.parametrize("service", ["s3", "ce"])
    def test_a_policy_that_raises_names_the_default_chain_too(self, registry, service):
        """The policy runs the AWS CLI; a failure there must not take the card down."""
        from kiro_crew import aws_consent
        from kiro_crew.dashboard.handlers import aws_consent as consent_handlers
        from kiro_crew.deploy import profiles as deploy_profiles

        class _Broken:
            async def resolve_consent_target(self):
                raise RuntimeError("no sandbox")

        assert service in aws_consent.GATED_SERVICES and aws_consent.SERVICE_LABELS[service]
        registry[seams.SEAM_AWS_ACCOUNT_POLICY] = ("app-a", _Broken())
        target = asyncio.run(consent_handlers._effective_target(service))
        assert target == ("", deploy_profiles.DEFAULT_REGION)

    def test_the_voice_services_never_ask_the_policy(self, registry, monkeypatch):
        from kiro_crew.dashboard.handlers import aws_consent as consent_handlers
        from kiro_crew.slack.handler import _vc

        registry[seams.SEAM_AWS_ACCOUNT_POLICY] = ("app-a", object())  # answers no call
        monkeypatch.setattr(_vc, "aws_profile", "voice")
        monkeypatch.setattr(_vc, "region", "eu-west-1")
        target = asyncio.run(consent_handlers._effective_target("polly"))
        assert target == ("voice", "eu-west-1")

    @pytest.mark.parametrize(
        ("settings", "status"),
        [
            ({"sso_session": "corp"}, "expired"),
            ({"sso_start_url": "https://example.awsapps.com/start"}, "expired"),
            ({"login_session": "arn:aws:iam::111122223333:user/x"}, "expired"),
            ({"credential_process": "/bin/tool", "login_session": "x"}, "unavailable"),
            ({}, "unavailable"),
        ],
        ids=["sso", "legacy-sso", "aws-login", "credential-process", "static-keys"],
    )
    def test_the_project_pill_reads_the_profiles_own_settings(
        self, registry, monkeypatch, settings, status
    ):
        from kiro_crew import aws_consent
        from kiro_crew.dashboard.handlers import aws_project_profile as handler
        from kiro_crew.deploy import profiles as deploy_profiles

        registry.pop(seams.SEAM_AWS_ACCOUNT_POLICY, None)
        settings = {"region": "eu-west-1", **settings}
        seen = []

        def run_aws(args, profile, timeout=30):
            assert args[:2] == ["configure", "get"] and profile == "dev"
            value = settings.get(args[2], "")
            return (0, value + "\n", "") if value else (1, "", "")

        async def probe(profile, region, **_kw):
            seen.append((profile, region))
            return aws_consent.Identity(ok=False, detail="no")

        monkeypatch.setattr(deploy_profiles.engine, "run_aws", run_aws)
        monkeypatch.setattr(aws_consent, "probe_identity", probe)
        assert asyncio.run(handler._profile_status("dev")) == status
        assert seen == [("dev", "eu-west-1")]

    def test_a_profile_name_that_the_probe_refuses_is_not_called_expired(
        self, registry, monkeypatch
    ):
        """AWS was never asked about it, so no sign-in would clear the warning."""
        from kiro_crew.dashboard.handlers import aws_project_profile as handler
        from kiro_crew.deploy import profiles as deploy_profiles

        registry.pop(seams.SEAM_AWS_ACCOUNT_POLICY, None)

        def run_aws(args, profile, timeout=30):
            value = {"sso_session": "corp"}.get(args[2], "")
            return (0, value + "\n", "") if value else (1, "", "")

        monkeypatch.setattr(deploy_profiles.engine, "run_aws", run_aws)
        assert asyncio.run(handler._profile_status("_dev")) == "unavailable"


_ADOPTED_SEAMS = """
APP_ID = "fixture-app"


class _Provider:
    def answer(self):
        from . import helper

        return helper.ANSWER


def register(registry):
    problems = []
    try:
        registry.register(registry.SEAM_FIXTURE, APP_ID, _Provider())
    except ValueError as exc:
        problems.append(str(exc))
    return problems
"""

_ADOPTED_HELPER = 'ANSWER = "from the adopted tree"\n'


@pytest.fixture()
def adopted_tree(unloaded_registry, monkeypatch, tmp_path):
    """A pin row with no wheel copy, adopted under pin trust, whose tree ships the hook."""
    from kiro_crew.apps import adopted_seams

    tree = tmp_path / "fixture-app"
    (tree / "backend").mkdir(parents=True)
    (tree / "backend" / "seams.py").write_text(_ADOPTED_SEAMS, encoding="utf-8")
    (tree / "backend" / "helper.py").write_text(_ADOPTED_HELPER, encoding="utf-8")
    state: dict = {
        "trusted": True,
        "denied": None,
        "governance": None,
        "admission": None,
        "asked": [],
        "rows": [],
    }
    monkeypatch.setattr(seams, "SEAM_FIXTURE", "fixture_seam", raising=False)
    monkeypatch.setattr(
        "kiro_crew.apps.builtin_adoption_pins.load_adoption_pins", lambda: {"fixture-app": None}
    )

    def _trusted(name):
        state["asked"].append(name)
        return state["trusted"]

    monkeypatch.setattr("kiro_crew.apps.builtin_adoption_gate.adopted_under_pin_trust", _trusted)
    monkeypatch.setattr(
        "kiro_crew.apps.execution.app_execution_denied", lambda name, **_kw: state["denied"]
    )

    def _answer(key):
        def _decide(name, **_kw):
            if isinstance(state[key], Exception):
                raise state[key]
            return state[key]

        return _decide

    monkeypatch.setattr("kiro_crew.apps.manager._app_activation_denied", _answer("governance"))
    monkeypatch.setattr("kiro_crew.apps.admission.app_admission_denied", _answer("admission"))
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", lambda name: None)

    class _Rows:
        def log_api_access(self, **row):
            state["rows"].append(row)

    monkeypatch.setattr("kiro_crew.sel.sel", lambda: _Rows())
    monkeypatch.setattr("kiro_crew.apps.manager.app_dir", lambda name: tmp_path / name)
    root = adopted_seams.namespace_root("fixture-app")
    yield state
    for key in [k for k in sys.modules if k == root or k.startswith(root + ".")]:
        del sys.modules[key]  # flake-ok: only the namespace this fixture's own load created


def _adopted_load_error():
    """What ``register_adopted_seams`` raised for the fixture tree, or ``None``."""
    from kiro_crew.apps import adopted_seams

    try:
        adopted_seams.register_adopted_seams("fixture-app", seams)
    except BaseException as exc:  # noqa: BLE001 - the test reads whatever left the loader
        return exc
    return None


def _first_lookup(seam):
    """The provider the first lookup answers, and the ``SystemExit`` that left it, if any."""
    try:
        return seams.provider(seam), None
    except SystemExit as exc:
        return None, exc


class TestAnAdoptedTreeWhoseWheelCopyIsGone:
    """§ 33 row 5: the tree adopted under pin trust registers what the deleted copy did."""

    def test_its_providers_answer_from_their_own_namespace(self, adopted_tree):
        from kiro_crew.apps import adopted_seams

        provider = seams.provider("fixture_seam")
        assert provider is not None, "the adopted tree registered nothing"
        assert provider.answer() == "from the adopted tree"
        assert type(provider).__module__.startswith(adopted_seams.namespace_root("fixture-app"))
        assert seams._builtin_providers["fixture_seam"][0] == "fixture-app"
        assert adopted_tree["asked"] == ["fixture-app"]

    def test_the_running_copys_unload_hands_the_seam_back_to_it(self, adopted_tree):
        from kiro_crew.apps import module_loader

        adopted = seams.provider("fixture_seam")
        running = object()
        seams.register("fixture_seam", "fixture-app", running)
        assert seams.provider("fixture_seam") is running
        module_loader.unload_app_modules("fixture-app")
        assert seams.provider("fixture_seam") is adopted
        assert adopted.answer() == "from the adopted tree"

    @pytest.mark.parametrize("excluded", [False, True])
    def test_an_app_adopted_after_the_one_time_load_registers_too(self, adopted_tree, excluded):
        from kiro_crew.apps import module_loader

        adopted_tree["trusted"] = False
        assert seams.provider("fixture_seam") is None
        adopted_tree["trusted"] = True
        if excluded:
            adopted_tree["governance"] = "app 'fixture-app' is not allowed by the apps scope"
        assert seams.provider("fixture_seam") is None, "the load runs once"
        seams.load_adopted_app("fixture-app")
        adopted = seams.provider("fixture_seam")
        assert (adopted is None) is excluded
        if not excluded:
            seams.register("fixture_seam", "fixture-app", object())
            module_loader.unload_app_modules("fixture-app")
            assert seams.provider("fixture_seam") is adopted

    def test_an_app_adopted_before_the_one_time_load_is_left_to_it(self, adopted_tree):
        seams.load_adopted_app("fixture-app")
        assert adopted_tree["asked"] == []
        assert seams.provider("fixture_seam") is not None

    @pytest.mark.parametrize("why", ["untrusted", "denied"])
    def test_a_record_without_pin_trust_is_never_loaded(self, adopted_tree, why):
        from kiro_crew.apps import adopted_seams

        if why == "untrusted":
            adopted_tree["trusted"] = False
        else:
            adopted_tree["denied"] = "not granted"
        assert seams.provider("fixture_seam") is None
        root = adopted_seams.namespace_root("fixture-app")
        assert not [k for k in sys.modules if k.startswith(root)]

    @pytest.mark.parametrize(
        "key, value",
        [
            ("governance", "app 'fixture-app' is not allowed by the apps scope"),
            ("admission", "app 'fixture-app' is banned (kill-switch)"),
            ("governance", RuntimeError("policy unreadable")),
            ("admission", OSError("policy unreadable")),
        ],
    )
    def test_a_banned_or_disallowed_record_is_never_loaded(self, adopted_tree, key, value):
        """The ceilings boot and enable apply hold here too, and an unreadable one refuses."""
        from kiro_crew.apps import adopted_seams

        adopted_tree[key] = value
        assert seams.provider("fixture_seam") is None
        root = adopted_seams.namespace_root("fixture-app")
        assert not [k for k in sys.modules if k.startswith(root)], "its code ran"
        assert [r["outcome"] for r in adopted_tree["rows"]] == ["denied"]
        assert adopted_tree["rows"][0]["operation"] == "app_seams_load"

    def test_a_tree_adopted_at_an_earlier_pin_registers_with_no_argument(
        self, adopted_tree, tmp_path
    ):
        """An earlier pin's ``register()`` takes no parameter and registers on its own."""
        hook = tmp_path / "fixture-app" / "backend" / "seams.py"
        hook.write_text(
            _ADOPTED_SEAMS.replace("def register(registry):", "def register():")
            .replace(
                "registry.register(registry.SEAM_FIXTURE,", "_seams.register(_seams.SEAM_FIXTURE,"
            )
            .replace(
                'APP_ID = "fixture-app"',
                'from kiro_crew.apps import seams as _seams\n\nAPP_ID = "fixture-app"',
            ),
            encoding="utf-8",
        )
        provider = seams.provider("fixture_seam")
        assert provider is not None, "the earlier pin's hook registered nothing"
        assert provider.answer() == "from the adopted tree"
        assert seams._builtin_providers["fixture_seam"][0] == "fixture-app"

    def test_a_tree_without_the_hook_registers_nothing(self, adopted_tree, tmp_path):
        (tmp_path / "fixture-app" / "backend" / "seams.py").unlink()
        assert seams.provider("fixture_seam") is None

    def test_a_broken_tree_is_skipped(self, adopted_tree, tmp_path):
        (tmp_path / "fixture-app" / "backend" / "seams.py").write_text("raise RuntimeError\n")
        assert seams.provider("fixture_seam") is None
        assert seams.aws_account_policy() is not None, "one broken tree took the others down"

    @pytest.mark.parametrize(
        "body",
        [
            "from . import helper\nimport sys\nsys.exit(3)\n",
            "import sys\n\n\ndef register(registry):\n    sys.exit('missing helper')\n",
        ],
        ids=["module body", "register call"],
    )
    def test_a_tree_that_exits_is_skipped_and_the_rest_still_load(
        self, adopted_tree, tmp_path, monkeypatch, caplog, body
    ):
        from kiro_crew.apps import adopted_seams

        later = tmp_path / "fx-zlater" / "backend"
        later.mkdir(parents=True)
        (later / "seams.py").write_text(
            _ADOPTED_SEAMS.replace("fixture-app", "fx-zlater"), encoding="utf-8"
        )
        (later / "helper.py").write_text(_ADOPTED_HELPER, encoding="utf-8")
        (tmp_path / "fixture-app" / "backend" / "seams.py").write_text(body, encoding="utf-8")
        monkeypatch.setattr(
            "kiro_crew.apps.builtin_adoption_pins.load_adoption_pins",
            lambda: {"fixture-app": None, "fx-zlater": None},
        )
        frozen = []
        monkeypatch.setattr(seams, "_register_frozen_worker_slot_modes", frozen.append)
        roots = [adopted_seams.namespace_root(n) for n in ("fixture-app", "fx-zlater")]
        try:
            with caplog.at_level("WARNING", logger=seams.logger.name):
                found, escaped = _first_lookup("fixture_seam")
            answer = found.answer() if found is not None else None
        finally:
            for key in [k for k in sys.modules if k.split(".")[0] == roots[1]]:
                del sys.modules[key]  # flake-ok: only the namespace this test's own load created
        assert escaped is None, "the exit left the one-time load"
        assert answer == "from the adopted tree"
        assert len(frozen) == 1, "the frozen worker slot modes were skipped"
        assert seams._builtins_loaded
        assert not [k for k in sys.modules if k.split(".")[0] == roots[0]]
        failed = [
            r
            for r in caplog.records
            if r.name == seams.logger.name and r.exc_info and r.exc_info[0] is ImportError
        ]
        assert [r.getMessage() for r in failed] == [
            "could not load the seam providers of fixture-app"
        ]

    def test_a_tree_that_registers_then_exits_keeps_its_modules(self, adopted_tree, tmp_path):
        body = _ADOPTED_SEAMS.replace("    return problems", "    raise SystemExit(3)")
        (tmp_path / "fixture-app" / "backend" / "seams.py").write_text(body, encoding="utf-8")
        found, escaped = _first_lookup("fixture_seam")
        assert escaped is None, "the exit left the one-time load"
        assert found.answer() == "from the adopted tree"

    def test_a_provider_kept_after_a_body_exit_never_runs_the_hook_again(
        self, adopted_tree, tmp_path
    ):
        backend = tmp_path / "fixture-app" / "backend"
        (backend / "seams.py").write_text(
            "import sys\n"
            "from kiro_crew.apps import seams as _core\n\n"
            "MARK = 'from the first run'\n\n\n"
            "class _Provider:\n"
            "    def answer(self):\n"
            "        from . import helper\n\n"
            "        return helper.SEEN\n\n\n"
            "_core.register('fixture_seam', 'fixture-app', _Provider())\n"
            "sys.exit(3)\n",
            encoding="utf-8",
        )
        (backend / "helper.py").write_text(
            "from .seams import MARK\n\nSEEN = MARK\n", encoding="utf-8"
        )
        found, escaped = _first_lookup("fixture_seam")
        assert escaped is None, "the exit left the one-time load"
        try:
            answer = found.answer()
        except BaseException as exc:  # noqa: BLE001 - the test reads whatever the call raised
            answer = exc
        assert answer == "from the first run"

    def test_an_exit_is_logged_by_type_alone_and_without_its_cause(self, adopted_tree, tmp_path):
        body = "import sys\nsys.exit('first line\\rforged line')\n"
        (tmp_path / "fixture-app" / "backend" / "seams.py").write_text(body, encoding="utf-8")
        error = _adopted_load_error()
        assert isinstance(error, ImportError), repr(error)
        assert str(error) == "the seam providers of 'fixture-app' failed to load: SystemExit"
        assert error.__cause__ is None
        assert error.__suppress_context__

    def test_a_decode_error_is_logged_without_the_bytes_it_read(self, adopted_tree, tmp_path):
        body = "data = b'\\xff\\xfe secret-token'.decode('utf-8')\n"
        (tmp_path / "fixture-app" / "backend" / "seams.py").write_text(body, encoding="utf-8")
        error = _adopted_load_error()
        assert isinstance(error, ImportError), repr(error)
        assert (
            str(error) == "the seam providers of 'fixture-app' failed to load: UnicodeDecodeError"
        )
        assert isinstance(error.__cause__, UnicodeDecodeError)

    def test_a_hook_that_fails_on_a_missing_file_is_a_failed_load(self, adopted_tree, tmp_path):
        from kiro_crew.apps import adopted_seams

        body = "from . import helper\n\nopen(__file__ + '.absent').read()\n"
        (tmp_path / "fixture-app" / "backend" / "seams.py").write_text(body, encoding="utf-8")
        error = _adopted_load_error()
        assert isinstance(error, ImportError), repr(error)
        assert isinstance(error.__cause__, FileNotFoundError)
        leftover = [
            k for k in sys.modules if k.startswith(adopted_seams.namespace_root("fixture-app"))
        ]
        assert leftover == []

    def test_the_module_snapshot_reads_a_copy_of_sys_modules(self, monkeypatch):
        import types

        from kiro_crew.apps import module_loader

        fired: list[int] = []

        class _Churn(str):
            def startswith(self, *args):
                if not fired:
                    fired.append(1)
                    monkeypatch.setitem(sys.modules, "churn_added_by_probe", types.ModuleType("x"))
                return False

        monkeypatch.setitem(sys.modules, _Churn("churn_probe"), types.ModuleType("churn_probe"))
        error = None
        try:
            module_loader._app_module_snapshot("probe-app")
        except RuntimeError as exc:
            error = exc
        assert fired, "the probe never ran"
        assert error is None, "the snapshot walked sys.modules while another thread changed it"

    def test_a_shipped_copy_is_never_loaded_from_its_tree(self, adopted_tree, tmp_path):
        root = tmp_path / "builtins"
        (root / "fixture_app").mkdir(parents=True)
        (root / "fixture_app" / "app.json").write_text("{}", encoding="utf-8")
        seams._load_adopted_seams(root)
        assert adopted_tree["asked"] == []

    def test_a_tree_registers_under_its_own_id_alone(self, registry):
        from kiro_crew.apps.adopted_seams import OwnIdRegistry

        own = OwnIdRegistry("fixture-app", seams)
        with pytest.raises(ValueError, match="cannot register as 'other-app'"):
            own.register("probe", "other-app", object())
        assert seams.provider("probe") is None
        assert own.SEAM_CREW_RUNTIME == seams.SEAM_CREW_RUNTIME
        with pytest.raises(AttributeError):
            own._providers  # noqa: B018 - the registry's state is not served
