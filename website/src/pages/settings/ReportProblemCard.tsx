import { useState } from 'react'
import { LifeBuoy, Flag } from 'lucide-react'
import { Card, CardTitle, Btn } from '../../components/ui'
import ReportProblemModal from '../../components/ReportProblemModal'

import { i18nT } from '../../i18n/t'

/**
 * Settings › About › "Report a Problem".
 *
 * Thin entry point: the whole flow lives in the shared
 * :file:`components/ReportProblemModal.tsx`, which the nav rail's "Report
 * issue" link mounts too — this card only owns the Support section's own copy
 * and the open/close state.
 */
export default function ReportProblemCard() {
  const [open, setOpen] = useState(false)

  return (
    <>
      <Card>
        <CardTitle>
          <LifeBuoy size={15} className="lucide-inline" />{' '}
          {i18nT('pages.settings.reportProblemCard.support')}
        </CardTitle>
        {/* The button names the action. The report sends data off this
            computer, so what it carries stays visible under the button. The
            line is already short, so no info button. */}
        <div className="py-1.5">
          <Btn onClick={() => setOpen(true)}>
            <Flag size={13} className="lucide-inline" />{' '}
            {i18nT('pages.settings.reportProblemCard.report_a_problem')}
          </Btn>
          <p className="mt-1 text-[12px] text-muted" data-testid="report-problem-blurb">
            {i18nT('pages.settings.reportProblemCard.blurb')}
          </p>
        </div>
      </Card>

      <ReportProblemModal open={open} onClose={() => setOpen(false)} />
    </>
  )
}
