/**
 * The crewmate's Dashboard tab shows the crewmate's own dynamic dashboard and
 * nothing else: no view switch, no crew-log panel.
 */
import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import { renderWithProviders as render } from "./helpers";

vi.mock("../pages/members/CrewDynamicDashboard", () => ({
  default: (p: { target: { slug: string }; displayName: string; running?: boolean; onOpenLink?: (url: string) => boolean }) => (
    <button type="button" data-testid="frame-stub" data-running={String(p.running)} onClick={() => p.onOpenLink?.("https://dash.example/artifacts/x")}>
      {`${p.target.slug}/${p.displayName}`}
    </button>
  ),
}));

import CrewDashboardTab from "../pages/members/CrewDashboardTab";

// The readiness chain both cases wait on: rendering the tab reaches a
// `React.lazy` boundary, so the stub only mounts after that dynamic import
// resolves on a later microtask. The timeout is explicit rather than implicit so
// a failure reads as "the lazy import never resolved" instead of as the default
// expiring on an unnamed wait.
const LAZY_IMPORT_READY = { timeout: 2000 };

describe("CrewDashboardTab", () => {
  it("shows only the mate's own page", async () => {
    render(<CrewDashboardTab slug="ada" member="Ada" displayName="Ada" />);
    expect(
      (await screen.findByTestId("frame-stub", undefined, LAZY_IMPORT_READY)).textContent,
    ).toBe("ada/Ada");
    expect(screen.queryByRole("radio")).toBeNull();
    expect(screen.queryByTestId("crew-dashboard-log")).toBeNull();
  });

  it("falls back to the member name when no display name is given", async () => {
    render(<CrewDashboardTab slug="ada" member="Ada" displayName="" />);
    expect(
      (await screen.findByTestId("frame-stub", undefined, LAZY_IMPORT_READY)).textContent,
    ).toBe("ada/Ada");
  });

  it("tells the page whether the mate's thread is running a turn", async () => {
    render(<CrewDashboardTab slug="ada" member="Ada" displayName="Ada" running />);
    expect(await screen.findByTestId("frame-stub", undefined, LAZY_IMPORT_READY)).toHaveAttribute("data-running", "true");
  });

  it("hands the host's link opener to the page", async () => {
    const onOpenLink = vi.fn(() => true);
    render(<CrewDashboardTab slug="ada" member="Ada" displayName="Ada" onOpenLink={onOpenLink} />);
    fireEvent.click(await screen.findByTestId("frame-stub", undefined, LAZY_IMPORT_READY));
    expect(onOpenLink).toHaveBeenCalledWith("https://dash.example/artifacts/x");
  });
});
