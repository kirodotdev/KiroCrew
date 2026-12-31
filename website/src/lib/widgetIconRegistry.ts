// Who loads the icon registry for `<mcwidget>` frames.
//
// The registry chunk (app-sdk shared-modules) pulls in the app SDK and UI kit.
// The first-load chunking (scripts/lib/firstLoadGroup.mjs) moves into
// `first-load-shared` every module an app window reaches by ANY import, dynamic
// included, and an app window reaches `WidgetFrame`. So `WidgetFrame` must not
// reach the registry's `import()` itself: the dashboard entry (main.tsx)
// registers the loader here, and a window that registers none renders widget
// icons blank.

type RegistryLoader = () => Promise<unknown>

let loader: RegistryLoader | null = null

/** Set by the dashboard entry: loads the registry without reloading on a gone chunk. */
export function setWidgetIconRegistryLoader(next: RegistryLoader | null): void {
  loader = next
}

/** The registered loader, or null in a window that registered none. */
export function widgetIconRegistryLoader(): RegistryLoader | null {
  return loader
}
