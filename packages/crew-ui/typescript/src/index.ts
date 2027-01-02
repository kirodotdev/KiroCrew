/**
 * React hooks for an app that uses a Kiro Crew through the Crew API. PREVIEW.
 *
 *   import { createCrew } from '@aws/kiro-crew';
 *   import { CrewProvider, useBots, useResponseStream } from '@aws/kiro-crew-ui';
 *
 *   <CrewProvider crew={createCrew({ baseUrl, token })}>...</CrewProvider>
 *
 * Every read and every turn goes through the client `@aws/kiro-crew`; nothing here
 * talks to the gateway another way.
 */
export { CrewProvider, useCrew } from './CrewProvider.js';
export { connectionProblem, type ConnectionProblem } from './connection.js';
export { usePendingApprovals } from './approvals.js';
export { useBots, useConversationItems, useGrant, type GrantState } from './reads.js';
export { applyEvent, applyResponse, IDLE_TURN, itemView, type Turn, type TurnItem, type TurnStatus } from './turn.js';
export type { Loaded } from './useLoad.js';
export { useResponseStream, type ResponseStream } from './useResponseStream.js';

// Components. Their styles are in '@aws/kiro-crew-ui/styles.css', which the app imports once.
export {
  APPROVAL_NOTICE_LABELS,
  ApprovalNotice,
  type ApprovalNoticeLabels,
  type ApprovalNoticeProps,
} from './ApprovalNotice.js';
export { BOT_PICKER_LABELS, BotPicker, type BotPickerLabels, type BotPickerProps } from './BotPicker.js';
export { CHAT_VIEW_LABELS, ChatView, type ChatViewLabels, type ChatViewProps } from './ChatView.js';
export {
  CONNECT_BUTTON_LABELS,
  ConnectButton,
  type ConnectAnswer,
  type ConnectButtonLabels,
  type ConnectButtonProps,
  type ConnectRequest,
} from './ConnectButton.js';
export {
  CONNECTION_STATUS_LABELS,
  ConnectionStatus,
  type ConnectionStatusLabels,
  type ConnectionStatusProps,
} from './ConnectionStatus.js';
