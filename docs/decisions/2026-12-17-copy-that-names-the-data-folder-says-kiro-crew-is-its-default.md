# Copy that names the data folder says ~/.kiro/crew is only its default

Summary: A dashboard string or Settings help that names a folder or file in the data folder keeps its place and its meaning and says the path is the default ("config.json (in ~/.kiro/crew by default)"), never split into a visible line plus a hint; it pins the ten catalog keys and five field helps it lists.
Decided by: Bolin Chen (maintainer, @bolichen97)
Date: 2026-12-17

## Decision

A dashboard string or Settings help that names a folder or file in the data folder
keeps its place and its meaning, and says the path is the default, in the form the
catalog already uses: "config.json (in ~/.kiro/crew by default)", "~/.kiro/crew/themes/
by default", "the data directory (~/.kiro/crew/metrics by default)", "{{global}} (by
default)". It is not split into a visible line plus a hint. This pins, in English and
in every shipped language:

- `components.settingRef.orEditConfigJson`
- `pages.overview.mcpTab.apply_commits_to_kirocrew_mcp_json_provider_glob`
- `components.sessionAutomationPopover.gitlab_host_not_allowed`
- `components.tipCard.curated.local_telemetry_body`
- `pages.kiroCrewAgentsPage.subdirectory_inside_kiro_crew_where_this_workspa`
- `pages.overview.displayTab.choose_a_color_palette_each_theme_supports_dark`
- `pages.developer.featurePreviewsTab.decisions_pointer_skills_max_triggered`
- `pages.developer.featurePreviewsTab.decisions_endpoint_pointer`
- `pages.developer.featurePreviewsTab.decisions_history_pointer`
- `pages.developer.featurePreviewsTab.conductor_worker_guidance_desc`
- the Settings helps of `telemetry.enabled`, `telemetry.local_dir`,
  `telemetry.traces_enabled`, `snapshot_dir` and `skills.extra_paths`.

## Why

- The data folder moves with `KIROCREW_HOME`, so a literal `~/.kiro/crew/...` sends a
  reader with another data folder to files that are not read, or to another
  instance's live `config.json`. The README says user data lives under `~/.kiro/crew`
  by default and moves with `KIROCREW_HOME`.
- The same qualifier is already shipped and pinned in
  `2026-11-22-the-safety-switch-copy-says-only-what-each-switch-does.md`.
- Moving each line into a hint is a placement change the issue does not need. A
  Settings help is plain text that `GET /api/config/schema` and `config-baseline.json`
  carry, so it has no hint to move into.

## Evidence

- https://github.com/kirodotdev/KiroCrew/issues/52243#issuecomment-7800205897 --
  the maintainer's ruling.
- https://github.com/kirodotdev/KiroCrew/issues/52243 -- the issue.
- https://github.com/kirodotdev/KiroCrew/issues/53457 -- the three Settings helps it
  also names.
