import { usePendingApprovals } from './approvals.js';
import { httpUrl } from './links.js';

export interface ApprovalNoticeLabels {
  /** One approval that waits for the owner; `tool` is undefined when the gateway names none. */
  waiting: (tool: string | undefined) => string;
  open: string;
  /** Shown while the approvals cannot be read, so a stale list is never shown as current. */
  unavailable: string;
  /** Reads approvals again after a failed check. */
  retry: string;
}

export const APPROVAL_NOTICE_LABELS: ApprovalNoticeLabels = {
  waiting: (tool) => (tool ? `Waiting for the owner to approve ${tool}` : 'Waiting for the owner to approve a step'),
  open: 'Open in Kiro Crew',
  unavailable: 'Cannot check for approvals right now.',
  retry: 'Try again',
};

export interface ApprovalNoticeProps {
  conversation: string;
  /** Where the owner answers approvals, for example the Kiro Crew dashboard's address; used when an approval carries no `approval_url`. */
  openUrl?: string;
  labels?: Partial<ApprovalNoticeLabels>;
}

/**
 * Says which steps of a conversation wait for the owner's approval. Read only: the app
 * cannot answer an approval; the owner answers it in Kiro Crew. Shows nothing while
 * none waits, and says the approvals cannot be checked while a read fails. It holds one of the grant's event streams while mounted.
 */
export function ApprovalNotice({ conversation, openUrl, labels }: ApprovalNoticeProps) {
  const text = { ...APPROVAL_NOTICE_LABELS, ...labels };
  const approvals = usePendingApprovals(conversation);
  if (approvals.error) {
    return (
      <div className="kcui-root kcui-approvals kcui-approvals--note" role="status" aria-live="polite">
        <p className="kcui-line kcui-muted">{text.unavailable}</p>
        <button type="button" className="kcui-button" onClick={approvals.refresh}>{text.retry}</button>
      </div>
    );
  }
  const pending = approvals.data ?? [];
  return (
    <div className={pending.length > 0 ? 'kcui-root kcui-approvals' : undefined} role="status" aria-live="polite">
      {pending.length > 0 && <ul className="kcui-approvals__list">
        {pending.map((approval) => {
          const href = httpUrl(approval.approval_url) ?? httpUrl(openUrl);
          return (
            <li key={approval.id} className="kcui-approvals__item">
              <span className="kcui-dot kcui-dot--warn" aria-hidden="true" />
              <span>{text.waiting(approval.tool)}</span>
              {href && <a className="kcui-link" href={href} target="_blank" rel="noreferrer">{text.open}</a>}
            </li>
          );
        })}
      </ul>}
    </div>
  );
}
