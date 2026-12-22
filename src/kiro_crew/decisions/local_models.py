"""Local System One models the decision seam can use instead of hosted Jev.

A local model is an open-weight decision server the owner runs on this machine,
speaking the same ``/v1/systemone`` wire format Jev does, so :class:`SystemOneProvider`
talks to it unchanged. This module owns three things:

* the PRESETS the dashboard offers, each with the numbers a reader needs to
  choose one -- how close it comes to Jev, how much memory it needs, how slow it
  is on a CPU;
* :func:`is_loopback_endpoint`, the one test for "this endpoint is on this
  machine", which ``impl_systemone`` uses to withhold the Jev key and the provider
  route uses to decide whether a switch may carry consent across;
* :func:`endpoint_for`, which builds a preset's endpoint from a port, so no
  caller ever composes a local URL from caller-supplied text;
* what the gateway needs to RUN a preset itself (:mod:`.local_runtime`): the
  pinned weight files on Kiro Crew's model CDN, the dependency lock and the
  launcher, both shipped beside this module in ``local_servers/``.

The quality numbers are the share of Jev's correct answers each model matched on
the same 231 public JevBench items (easy, original and hard tiers). Jev answered
200 of them correctly (48/48, 71/72, 81/111); the hard tier gets its own number
because it is where the models separate. Each preset is measured on a 10-core CPU
unless its entry names another host. They are measurements of one host, not
guarantees, and the card says so.
"""

from __future__ import annotations

import ipaddress
import math
from dataclasses import asdict, dataclass, replace
from urllib.parse import urlsplit

import yarl

from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT
from kiro_crew.security import canonicalize_ip

#: Preset id that means "the hosted provider at the shipped default endpoint". The
#: VALUE stays ``"jev"``: it is stored in config and bound into consent, so a new
#: spelling would void every consent already given. ``PRESET_JEV`` is the former
#: name of the same constant.
PRESET_HOSTED = "jev"
PRESET_JEV = PRESET_HOSTED

#: Preset id, and the endpoint the provider route writes for it, meaning "no decision
#: model": nothing is sent, no local server runs, and every point uses its built-in
#: rules. Not a URL, so no client can dial it.
PRESET_NONE = "none"
ENDPOINT_NONE = "none"

#: The path every System One server answers on.
SYSTEMONE_PATH = "/v1/systemone"

#: Local ports the provider route accepts. Below 1024 needs privileges no model
#: server should run with; the upper bound is the TCP limit.
PORT_MIN = 1024
PORT_MAX = 65535


#: Where the pinned weights are served. A tampered object can only fail the sha256
#: pin, which is the trust anchor; the CDN is where bytes come from, not why they
#: are trusted.
MODEL_CDN = "https://dostcaqwrph3m.cloudfront.net"

#: A preset is recommended only on a machine with at least this many times its
#: peak memory, so running it never squeezes the owner's other sessions.
RECOMMEND_RAM_FACTOR = 4


@dataclass(frozen=True)
class ModelFile:
    """One weight file: its path under the model directory, sha256 and size."""

    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class LocalModel:
    """One local model the dashboard offers."""

    id: str
    name: str
    #: Model id sent in the request; local servers route on it or ignore it.
    model: str
    default_port: int
    #: Correct answers matched, as a percentage of Jev's, over all public items.
    jev_relative_pct: int
    #: The same ratio on the hard tier alone.
    hard_relative_pct: int
    #: Peak resident memory of the server, measured, in GB.
    peak_ram_gb: float
    #: Median seconds per decision on a CPU. Also the preset's declared typical
    #: answer time where it is above the local spec's (``gate.capabilities``).
    p50_secs: float
    #: 95th-percentile seconds per decision on a CPU.
    p95_secs: float
    #: ``provider.timeout_ms`` written when the preset is chosen. Each decision
    #: point still clamps its own wait, so a slow answer degrades to "no decision".
    timeout_ms: int
    #: Upstream commit of the weights; also the directory they are served from.
    revision: str
    #: Every file the server reads, pinned. Nothing else is downloaded.
    files: tuple[ModelFile, ...]
    #: Launcher and dependency lock, by name under ``local_servers/``.
    launcher: str
    requirements: str
    float32_peak_ram_gb: float | None = None

    @property
    def recommended_total_ram_gb(self) -> int:
        """Total machine memory at or above which the dashboard recommends this preset.

        :data:`RECOMMEND_RAM_FACTOR` times the server's peak, so the model takes at
        most a quarter of the machine and the owner's other sessions keep the rest.
        The card picks the first preset, in :data:`LOCAL_MODELS` order, whose
        threshold the machine meets, and hosted Jev when none is met.
        """
        return math.ceil(self.peak_ram_gb * RECOMMEND_RAM_FACTOR)

    @property
    def download_bytes(self) -> int:
        """Bytes of weights to fetch; the environment adds about 1 GB more."""
        return sum(f.size for f in self.files)

    def file_url(self, f: ModelFile) -> str:
        """The CDN url of *f*."""
        return f"{MODEL_CDN}/{self.id}/{self.revision}/{f.path}"


#: Recommended first: the best quality at a memory cost most workstations have.
LOCAL_MODELS: tuple[LocalModel, ...] = (
    LocalModel(
        id="plumb-4b",
        name="Plumb-4B",
        model="plumb-4b",
        default_port=8102,
        jev_relative_pct=103,
        hard_relative_pct=109,
        peak_ram_gb=14.8,
        p50_secs=2.4,
        p95_secs=32.0,
        timeout_ms=5000,
        revision="24f7bf77e7ee258a2d158c61ea2dce2b60321010",
        files=(
            ModelFile(
                "LICENSE", "3ddf9be5c28fe27dad143a5dc76eea25222ad1dd68934a047064e56ed2fa40c5", 11560
            ),
            ModelFile(
                "NOTICE", "f039a4e32f0a1f22da6ca65055a3bb6fa99cf33fe5d7dcec4e156a27a11d2ab5", 701
            ),
            ModelFile(
                "NOTICE-jevk5",
                "53df231ab1ada48bce57d4b9f7314c7e7db1f30369f852c1c946ba7637e5b614",
                1423,
            ),
            ModelFile(
                "chat_template.jinja",
                "a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715",
                7756,
            ),
            ModelFile(
                "config.json",
                "63f47812d0f11118e4d252d2b3ad488707eb9287a11589f4fd382a1d31182724",
                1979,
            ),
            ModelFile(
                "generation_config.json",
                "62153eb6c69f2e1f426beaa8002b7186437e949c7588167085df14e10e9c0a73",
                116,
            ),
            ModelFile(
                "jevk5_config.json",
                "a971c01fcf3ec161a03c61f5e3883b93fbd27696a529a54acd989845bf6fdead",
                22,
            ),
            ModelFile(
                "model.safetensors",
                "89e119ea07f4c5b4b6715560c7de6694ec3b777dfd0e62351da0b33986d2e1e1",
                8411558400,
            ),
            ModelFile(
                "tokenizer.json",
                "06b9509352d2af50381ab2247e083b80d32d5c0aba91c272ca9ff729b6a0e523",
                19989325,
            ),
            ModelFile(
                "tokenizer_config.json",
                "9cf04fffe3d8c3b85e439fb35c7acad0761ab51c422a8c4256d9f887c3a0be7d",
                1125,
            ),
        ),
        launcher="plumb_cpu.py",
        requirements="plumb-4b.requirements.txt",
    ),
    LocalModel(
        id="strands-decider-2b",
        name="Strands Decider v2 E2B",
        model="strands-decider-2b",
        default_port=8106,
        jev_relative_pct=101,
        hard_relative_pct=104,
        peak_ram_gb=9.7,
        p50_secs=1.1,
        p95_secs=3.4,
        timeout_ms=5000,
        revision="eca68159a790d1e7ff93559d166dc3fbe24d5975",
        # Strands Decider v2 E2B (strands-decider-E2B-gemma4-v2-2611), measured in
        # bfloat16 with 4 torch threads on an 8-vCPU x86 host with AMX. JevBench:
        # 202 of 231 correct (Jev: 200), 84 of 111 hard (Jev: 81). Peak memory is
        # 9.7 GB on long JevBench items and 6.6 GB on Kiro Crew's own request shapes.
        # Latency is Kiro Crew's shapes: p50 is model.route with no history, p95 the
        # 11-option skills.select menu.
        files=(
            ModelFile(
                "LICENSE",
                "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30",
                11358,
            ),
            ModelFile(
                "NOTICE",
                "85012916fa1247d58cdbf786496c3e6c86ed0e0ce7c86125d3075a0e6fb43cac",
                714,
            ),
            ModelFile(
                "config.json",
                "1b28f3d2c3100f6c594754b81107428bd7b822a7f48272ca681dae9d2ec38330",
                4954,
            ),
            ModelFile(
                "decision_config.json",
                "3eafa83fff4e497b4283ef684e59b6928011584901ae2b273c78ccf975b59b00",
                5746,
            ),
            ModelFile(
                "model.safetensors",
                "593a28a67754653c7ffffff80a5186f18966cc6262c2f4f097414c187e5fd48c",
                10246621918,
            ),
            ModelFile(
                "processor_config.json",
                "32bdf45d2ad4cc29a0822ddd157a182de76644f0419a6228d151495256e9813c",
                1689,
            ),
            ModelFile(
                "readout.safetensors",
                "37b3f1c4670f1afb78007624e3ec2a2f55503d9b78602216e2f29a4cfb5111f6",
                783472,
            ),
            ModelFile(
                "tokenizer.json",
                "cc8d3a0ce36466ccc1278bf987df5f71db1719b9ca6b4118264f45cb627bfe0f",
                32169626,
            ),
            ModelFile(
                "tokenizer_config.json",
                "9f4fec4b1dc6ecddf8f4a92e9caea5971c0e67d81309f3f9066a2bee8c362633",
                3082,
            ),
        ),
        launcher="strands_decider_cpu.py",
        requirements="strands-decider-2b.requirements.txt",
        float32_peak_ram_gb=29.4,
    ),
    LocalModel(
        id="laya",
        name="Laya",
        model="english",
        default_port=8104,
        jev_relative_pct=67,
        hard_relative_pct=47,
        peak_ram_gb=6.0,
        p50_secs=0.17,
        p95_secs=0.51,
        timeout_ms=2000,
        revision="55cf4c4ebb4ebe31b2550e8bdf3bd21b99753851",
        # The English checkpoint only: the repository also bundles multilingual and
        # typed-decision checkpoints the launcher never loads.
        files=(
            ModelFile(
                "LICENSE", "3ddf9be5c28fe27dad143a5dc76eea25222ad1dd68934a047064e56ed2fa40c5", 11560
            ),
            ModelFile(
                "NOTICE", "9258353699076c6b083c9b791fb55306b11952e52b1c6e9741b68a39bbea0bea", 285
            ),
            ModelFile(
                "encoder/config.json",
                "bf3ab80598fdccf414855a2ce80f22859e4492d06ca8a62ddd1cfb63972f8979",
                2083,
            ),
            ModelFile(
                "model.safetensors",
                "891102d372688fc2a094dac56a384bc537b87c63f21f9f3dac0be2b7cbc8d86c",
                842609210,
            ),
            ModelFile(
                "rl_agent_config.json",
                "ae287b56bbcf5f8c4f4541ae9dfd00c914c4c48b940b8398c3058af37ba92bbd",
                745,
            ),
            ModelFile(
                "tokenizer/tokenizer.json",
                "6c8aaa9a542084f2457eab775d4eeb51f92a70c0fd9de28d5edb0ddec3c08d30",
                3583228,
            ),
            ModelFile(
                "tokenizer/tokenizer_config.json",
                "50044de60daaa73df97d262e15a40d4faf0160e7d742df64b377877a1320dd12",
                308,
            ),
        ),
        launcher="laya_cpu.py",
        requirements="laya.requirements.txt",
    ),
)

_BY_ID = {m.id: m for m in LOCAL_MODELS}


def get(preset_id: object) -> LocalModel | None:
    """The preset named *preset_id*, or ``None`` for anything else."""
    return _BY_ID.get(preset_id) if isinstance(preset_id, str) else None


def endpoint_for(port: int) -> str:
    """The loopback endpoint of a local server on *port*. Raises on a bad port."""
    if isinstance(port, bool) or not isinstance(port, int) or not PORT_MIN <= port <= PORT_MAX:
        raise ValueError("port out of range")
    return f"http://127.0.0.1:{port}{SYSTEMONE_PATH}"


def is_loopback_endpoint(endpoint: object) -> bool:
    """Whether *endpoint* is an http(s) URL on a LITERAL loopback address.

    Literal addresses only: ``localhost`` is a name, and a hosts file or resolver
    decides where a name goes, so it is not proof the request stays on this
    machine. User info in the authority is refused too, since it is how a URL
    that reads as loopback is made to parse as another host. A missing port is
    still local: it means the scheme's default port on the same address, and
    reading it as remote would hand the Jev key to whatever holds port 80 here.
    """
    if not isinstance(endpoint, str):
        return False
    try:
        parts = urlsplit(endpoint.strip())
        parts.port  # raises on an out-of-range or non-numeric port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or "@" in parts.netloc:
        return False
    # The host is read the way aiohttp dials it: ``yarl.URL.raw_host`` applies IDNA
    # normalisation, which turns ``127。0。0。1``, fullwidth dots and circled digits
    # into ``127.0.0.1``. Then the same canonicalisation the browser and link-unfurl
    # host checks use: every spelling the resolver reads as a number without a
    # lookup -- ``127.1``, ``0x7f.1``, ``2130706433``, ``[::ffff:127.0.0.1]`` --
    # becomes the dotted quad it reaches. A name is left as it is and so is never
    # resolved.
    try:
        dialed = yarl.URL(endpoint.strip()).raw_host or ""
        addr = ipaddress.ip_address(canonicalize_ip(dialed))
    except ValueError:
        return False
    # The unspecified address is dialled as this machine: connecting to 0.0.0.0 or
    # [::] reaches whatever listens on the local port, so it is local for the key.
    return addr.is_loopback or addr.is_unspecified


def _is_route_built(endpoint: object) -> bool:
    """Whether *endpoint* has exactly the shape :func:`endpoint_for` builds."""
    if not isinstance(endpoint, str):
        return False
    try:
        # ``urlsplit`` itself raises on an unbalanced ``[`` in a hand-written address.
        port = urlsplit(endpoint.strip()).port
    except ValueError:
        return False
    if port is None or not PORT_MIN <= port <= PORT_MAX:
        return False
    return endpoint.strip() == endpoint_for(port)


def active_id(endpoint: object, model: object) -> str:
    """Which preset the configured provider matches: a local id, ``jev``, ``none``, or ``custom``.

    A preset is only ever the address the provider route builds itself; any other
    loopback spelling is a hand-written address and is reported as ``custom``, so
    the card keeps showing where it is set and that no key is sent to it.
    """
    if isinstance(endpoint, str) and endpoint.strip() == DECISION_PROVIDER_ENDPOINT_DEFAULT:
        return PRESET_JEV
    if isinstance(endpoint, str) and endpoint.strip() == ENDPOINT_NONE:
        return PRESET_NONE
    if _is_route_built(endpoint):
        for m in LOCAL_MODELS:
            if model == m.model:
                return m.id
    return "custom"


def as_payload(m: LocalModel, float32: bool = False) -> dict:
    """*m* as the JSON the dashboard reads: the numbers a reader chooses by.

    With *float32*, a preset that has a float32 figure reports it, and the threshold
    that figure gives, in place of its bfloat16 ones.
    """
    if float32 and m.float32_peak_ram_gb is not None:
        m = replace(m, peak_ram_gb=m.float32_peak_ram_gb)
    payload = asdict(m)
    for internal in ("files", "launcher", "requirements", "revision", "float32_peak_ram_gb"):
        payload.pop(internal)
    payload["download_bytes"] = m.download_bytes
    payload["recommended_total_ram_gb"] = m.recommended_total_ram_gb
    return payload
