// The attribute a `<mcwidget>` names a Lucide icon with (`<i data-lucide="check">`).
// Its own module so a caller can test for it without importing `widgetIcons.ts`,
// which pulls in lucide-react's whole namespace.
export const ICON_ATTRIBUTE = 'data-lucide'
