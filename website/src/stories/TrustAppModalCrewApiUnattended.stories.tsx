import type { Meta, StoryObj } from '@storybook/react-vite'
import TrustAppModal, { type TrustAppTarget } from '../components/appstore/TrustAppModal'

/**
 * The trust prompt for an App whose `permissions.crewApi` lists tools its Crew API
 * turns may run without asking (`turns.unattended:<tool>`). Each row leads with what
 * the tool lets the App do; a built-in with no plain wording is named by its id.
 * Use the theme toolbar for dark and light.
 */
const APP: TrustAppTarget = {
  name: 'issue-helper',
  displayName: 'Issue helper',
  origin: 'registry',
  trustRepository: 'https://github.com/example/issue-helper',
  retryInstalls: true,
  crewApi: [
    'responses:write',
    'bots:chat',
    'turns.unattended:fs_read',
    'turns.unattended:execute_bash',
    'turns.unattended:@tracker/list_issues',
  ],
}

const meta: Meta<typeof TrustAppModal> = {
  title: 'App Store/Trust prompt: unattended tools',
  component: TrustAppModal,
  args: {
    app: APP,
    pending: false,
    failed: false,
    granted: false,
    onCancel: () => {},
    onConfirm: () => {},
  },
}
export default meta

type Story = StoryObj<typeof TrustAppModal>

export const Declared: Story = {}

export const BuiltInWithNoPlainWording: Story = {
  args: { app: { ...APP, crewApi: ['responses:write', 'bots:chat', 'turns.unattended:introspect'] } },
}
