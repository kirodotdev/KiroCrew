import { OverlayPortal } from '../../../components/overlayRoot'
import SegmentedControl from '../../../components/SegmentedControl'
import { i18nT } from '../../../i18n/t'
import { GAP_PX } from '../workLayout'

export type WorkView = 'chat' | 'panel' | 'list'

/**
 * Chat | Panel | List: the work container's one-view switch. Shown only while the container is
 * narrower than ONE_VIEW_BELOW (workLayout.ts), when it can hold a single view. The chat is the
 * default; the panel or the list takes its place on request. Never an overlay: the chat is hidden
 * while another view shows (`data-work-view` on the page frame, sidebar-and-side-panel.css).
 * Drawn at the top centre of the container, above the other views.
 */
export default function WorkViewSwitch({ value, onChange, left, width }: {
  value: WorkView
  onChange: (next: WorkView) => void
  /** Left edge and width of the work container, in window pixels. */
  left: number
  width: number
}) {
  return (
    <OverlayPortal>
    <div
      data-testid="work-view-switch"
      className="fixed z-[70]"
      style={{ top: `calc(env(safe-area-inset-top, 0px) + ${42 + GAP_PX + 6}px)`, left, width, display: 'flex', justifyContent: 'center', pointerEvents: 'none' }}
    >
      <div style={{ pointerEvents: 'auto' }}>
        <SegmentedControl<WorkView>
          segments={[
            { key: 'chat', label: i18nT('components.crewLayout.element.chat') },
            { key: 'panel', label: i18nT('components.crewLayout.element.sidePanel') },
            { key: 'list', label: i18nT('pages.chatSidebar.sessions') },
          ]}
          value={value}
          onChange={onChange}
          collapse={false}
          layoutId="work-view"
          ariaLabel={i18nT('components.crewLayout.element.chat')}
        />
      </div>
    </div>
    </OverlayPortal>
  )
}
