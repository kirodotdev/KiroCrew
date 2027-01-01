# Installed Apps on the Crew API are on by default

Summary: The `installed_app_crew_api` Feature Preview is on by default and the owner can still turn it off: an App that declares `permissions.crewApi` gets a grant with the approved scopes and unattended tools, an App that declares none is unchanged, and the token exchange changes only for `{"audience": "crew-api"}`.
Decided by: Ray Xu (maintainer, @buluoray)
Date: 2026-12-18

## Decision

The **Let installed Apps chat with your Bots** Feature Preview
(`installed_app_crew_api`) is on by default. A config with no
`installed_app_crew_api` key reads as on, and only the owner's saved `false` turns
it off; the switch stays under Settings > Developer > Feature previews. An LTS build
still reads every Feature Preview as off.

With it on, an App that declares `permissions.crewApi` gets a Crew API grant of kind
`installed` with the scopes and the unattended tools (`turns.unattended:<tool>`) the
owner approved, made when the owner turns the App on. Two things do not change for an
App that does not use the Crew API:

- An App that declares no `permissions.crewApi` gets no grant, and its install,
  enable, disable and removal give the same results as with the switch off.
- The App token exchange (`POST /api/apps/{name}/token`) changes its answer only for
  a body that is a JSON object whose `audience` is exactly `"crew-api"`. Every other
  body gets the App Kit token as before.

The steps of the Crew API RFC's "Moving App Kit onto the contract" (moving `ctx`
services onto Crew API operations) are not carried by this switch: each ships behind
a Feature Preview of its own that is off by default.

This replaces, for this one switch, the owner's ruling of 2026-12-10 that the
installed-App Crew API work ships behind a Feature Preview that is off by default.

## Why

Unattended tools for installed Apps (`turns.unattended`) are a new capability that no
existing App reaches, and an App that runs its own Bots on a headless gateway needs
it so its unattended workers can run with nobody watching. Behind a switch that is off by default, no owner would have it. The
owner approved the change on 2026-12-18 on the condition that tests prove Apps that do
not declare `permissions.crewApi` and the plain token exchange are unchanged, and that
the switch stays so an owner can turn it off.

## Evidence

- The issue that states the decision and its conditions (turn it on by default, keep the switch, prove Apps without `permissions.crewApi` and the plain token exchange are unchanged), opened by the maintainer: https://github.com/kirodotdev/KiroCrew/issues/55503
