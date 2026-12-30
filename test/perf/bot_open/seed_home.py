"""Fill the bench gateway's home before it starts. Run by ``bench.py`` as a child.

``KIROCREW_HOME`` and ``KIRO_HOME`` name the gateway's homes and ``HOME`` the bench's
own throwaway home. The shape copies a busy install (metadata only, no content):

* Bots, declared through the product's own config save, each with a memory store and
  a workspace folder of its own, which its chat takes as its project;
* a skill catalog: crew skills in nested folders with scripts and references, a few
  user skills and many linked package skills under ``~/.kiro/skills``;
* agent specs, a few of which list dozens of ``skill://`` paths;
* many small chat files beside the Bots' own, the way workers and crons leave them.

The Bots' chat files are grown later, by ``bench.py``, once their threads exist.
"""

from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

_WORDS = ["alpha", "build", "check", "deploy", "fetch", "graph", "index", "merge", "query", "tests"]


def _body(rng: random.Random, name: str, size: int) -> str:
    head = (
        f"---\nname: {name}\ndescription: {name} runs a task in {rng.randint(2, 9)} steps\n---\n\n"
    )
    lines, n = [], len(head)
    while n < size:
        line = " ".join(rng.choice(_WORDS) for _ in range(12)) + "\n"
        lines.append(line)
        n += len(line)
    return head + "".join(lines)


def seed_skills(crew: Path, user: Path, agents: Path, packages: Path, counts: dict) -> None:
    from kiro_crew.testing.links import make_dir_link

    rng = random.Random(11)
    categories = ["auto", "capabilities", "kirocrew-dev", "pipeline", ""]
    crew_paths: list[Path] = []
    for i in range(counts["crew_skills"]):
        folder = crew / categories[i % len(categories)] / f"skill-{i}"
        (folder / "scripts").mkdir(parents=True, exist_ok=True)
        (folder / "references").mkdir(exist_ok=True)
        (folder / "SKILL.md").write_text(_body(rng, f"skill-{i}", rng.randint(8_000, 25_000)))
        for j in range(3):
            (folder / "scripts" / f"step{j}.py").write_text("print('x')\n" * rng.randint(10, 200))
            (folder / "references" / f"note{j}.md").write_text("note\n" * rng.randint(10, 300))
        crew_paths.append(folder / "SKILL.md")
    for i in range(counts["user_skills"]):
        folder = user / f"user-skill-{i}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(_body(rng, f"user-skill-{i}", rng.randint(8_000, 40_000)))
    package_paths: list[Path] = []
    for i in range(counts["linked_skills"]):
        folder = packages / f"package-skill-{i}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(
            _body(rng, f"package-skill-{i}", rng.randint(3_000, 20_000))
        )
        link = user / f"package-skill-{i}"
        if not os.path.lexists(link):
            make_dir_link(link, folder)
        package_paths.append(folder / "SKILL.md")
    agents.mkdir(parents=True, exist_ok=True)
    for i in range(counts["agents"]):
        if i < 5 and package_paths:
            pick = rng.sample(package_paths, min(38, len(package_paths)))
            resources = [f"skill://{path}" for path in pick]
        elif i < 14 and crew_paths:
            pick = rng.sample(crew_paths, min(6, len(crew_paths)))
            resources = [f"skill://{path}" for path in pick]
        else:
            resources = []
        spec = {"name": f"bench-agent-{i}", "description": "seeded", "resources": resources}
        (agents / f"bench-agent-{i}.json").write_text(json.dumps(spec))


def seed_small_sessions(sessions: Path, count: int) -> None:
    """Small chat files, the way finished workers, subagents and crons leave them."""
    sessions.mkdir(parents=True, exist_ok=True)
    meta = {"_type": "metadata", "created_at": "2026-12-01T00:00:00+00:00", "last_consolidated": 0}
    for i in range(count):
        kind = "subagent" if i % 4 == 0 else "dashboard"
        stem = f"{kind}_chat-{50000 + i}-1797000000"
        rows = [json.dumps({**meta, "title": f"work {i}"})]
        for j in range(6):
            rows.append(
                json.dumps(
                    {
                        "role": "user" if j % 2 == 0 else "assistant",
                        "content": f"message {j} of chat {i}",
                        "ts": f"2026-12-01T00:00:{j:02d}+00:00",
                        "meta": {"mid": f"s{i}m{j}"},
                    }
                )
            )
        path = sessions / f"{stem}.jsonl"
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        old = 1796000000 + i
        os.utime(path, (old, old))


def seed_bots(bots: int) -> list[dict]:
    from real_data_home import refuse_real_home

    from kiro_crew.config.loader import KiroCrewConfig, workspace_dir_from_entry
    from kiro_crew.config.loader_config import KiroCrewAgentConfig
    from kiro_crew.config.memory_sections import MemoryStoreConfig
    from kiro_crew.member_workspace import AUTO_WORKSPACE, provision_member_workspace

    crew_home = Path(os.environ["KIROCREW_HOME"])
    stores = crew_home / "memory_stores"
    refuse_real_home()
    refuse_real_home(crew_home)
    cfg = KiroCrewConfig.load()
    out = []
    for i in range(bots):
        slug = f"bench-bot-{i}"
        store = f"member-{slug}-{i:032x}"
        cfg.memory_stores[store] = MemoryStoreConfig(
            owner_member_id=slug, owner_member=slug, memory_version=2
        )
        cfg.agents[slug] = KiroCrewAgentConfig(
            member_id=slug,
            kiro_agent=slug,
            workspace=AUTO_WORKSPACE,
            memory_store=store,
            display_name=f"Bench Bot {i}",
        )
        # A Bot works in a folder of its own, which its chat takes as its project.
        workspace = provision_member_workspace(cfg, slug)
        workspace_dir_from_entry(cfg.workspaces[workspace]).mkdir(parents=True, exist_ok=True)
        # A member store is provisioned with its member; the notebook files are
        # what every session of the member reads first.
        notebook = stores / store / "memory"
        notebook.mkdir(parents=True, exist_ok=True)
        for name, heading in (
            ("preferences.md", "Member Preferences"),
            ("projects.md", "Member Projects"),
        ):
            (notebook / name).write_text(f"# {heading}\n", encoding="utf-8")
        out.append({"slug": slug, "member": slug, "store": store})
    cfg.save()
    return out


def main() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # test/, for a bare child
    from real_data_home import refuse_real_home

    plan = json.loads(sys.argv[1])
    crew_home = Path(os.environ["KIROCREW_HOME"])
    kiro_home = Path(os.environ["KIRO_HOME"])
    user_home = Path(os.environ["HOME"])
    refuse_real_home()
    refuse_real_home(crew_home, kiro_home, user_home / ".kiro")
    seed_skills(
        crew_home / "skills",
        user_home / ".kiro" / "skills",
        kiro_home / "agents",
        user_home / "packages" / "skills",
        plan["counts"],
    )
    seed_small_sessions(crew_home / "sessions", plan["counts"]["small_sessions"])
    print(json.dumps({"bots": seed_bots(plan["counts"]["bots"])}))


if __name__ == "__main__":
    main()
