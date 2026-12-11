/** The `?view=` drill-ins `OverviewPage` accepts. Each one draws its own
 *  back row and title. On Settings > Usage only `USAGE_PAGE_DRILL_VIEW` is a
 *  drill-in, so Settings leaves out the tab's own title and back bar only
 *  while it is open; `?view=usage` there is the Usage page itself. */
export const OVERVIEW_DRILL_VIEWS = ['usage', 'wakatime'] as const
export type OverviewDrillView = (typeof OVERVIEW_DRILL_VIEWS)[number]

export function isOverviewDrillView(view: string | null): view is OverviewDrillView {
  return (OVERVIEW_DRILL_VIEWS as readonly string[]).includes(view ?? '')
}

export const USAGE_PAGE_DRILL_VIEW: OverviewDrillView = 'wakatime'
