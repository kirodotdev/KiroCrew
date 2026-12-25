/**
 * A multi-file drop on the Files listing keeps every refused or failed file in the
 * upload strip, not only the last one: the strip is one slot, so each failure used to
 * replace the one before it and the earlier files were never named.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor } from '@testing-library/react'

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return {
    ...actual,
    awsControlApi: {
      driveList: vi.fn(),
      driveUpload: vi.fn(),
      driveSearch: vi.fn(),
      shares: vi.fn(),
      library: vi.fn(),
      backup: vi.fn(),
    },
  }
})

vi.mock('../../api/client', () => ({
  api: { awsConsent: vi.fn(), grantAwsConsent: vi.fn(), revokeAwsConsent: vi.fn() },
}))

import { awsControlApi, AwsControlError } from './api'
import { renderDrive, stubDrivePresent } from '../../test/DrivePageTestUtils'

const dt = (files: File[]): DataTransfer =>
  ({
    types: ['Files'], files: files as unknown as FileList, getData: () => '', setData: () => {},
    effectAllowed: 'none',
  }) as unknown as DataTransfer

const md = (name: string) => new File(['x'], name, { type: 'text/markdown' })

beforeEach(() => {
  vi.resetAllMocks()
  stubDrivePresent()
  localStorage.clear()
})

async function drop(files: File[]) {
  await renderDrive('drive')
  fireEvent.drop(await screen.findByTestId('drive-section'), { dataTransfer: dt(files) })
}

describe('upload strip after a multi-file drop', () => {
  it('names every file whose upload failed on the wire', async () => {
    vi.mocked(awsControlApi.driveUpload).mockRejectedValue(new AwsControlError('aws_failed', 502))
    const names = ['first.md', 'second.md']
    await drop(names.map(md))
    await waitFor(() => expect(awsControlApi.driveUpload).toHaveBeenCalledTimes(names.length))
    await waitFor(() => {
      const text = screen.getByTestId('drive-upload-error').textContent ?? ''
      for (const name of names) expect(text).toContain(name)
    })
  })

  it('names every file refused for its name', async () => {
    vi.mocked(awsControlApi.driveUpload).mockResolvedValue({ uploaded: true } as never)
    const refused = ['Résumé.md', 'notes #2.md']
    const accepted = ['good.md']
    await drop([...refused, ...accepted].map(md))
    await waitFor(() => {
      const text = screen.getByTestId('drive-upload-error').textContent ?? ''
      for (const name of refused) expect(text).toContain(name)
      for (const name of accepted) expect(text).not.toContain(name)
    })
    await waitFor(() => expect(awsControlApi.driveUpload).toHaveBeenCalledTimes(accepted.length))
    // driveUpload(account, section, key, body): a root drop's key is the bare name.
    expect(vi.mocked(awsControlApi.driveUpload).mock.calls.map((c) => c[2])).toEqual(accepted)
  })

  it('names a refused file and a failed one together', async () => {
    vi.mocked(awsControlApi.driveUpload).mockRejectedValue(new AwsControlError('aws_failed', 502))
    await drop([md('Q3, final.md'), md('doomed.md')])
    await waitFor(() => {
      const text = screen.getByTestId('drive-upload-error').textContent ?? ''
      expect(text).toContain('Q3, final.md')
      expect(text).toContain('doomed.md')
    })
  })

  it('still names a single failed file', async () => {
    vi.mocked(awsControlApi.driveUpload).mockRejectedValueOnce(new AwsControlError('aws_failed', 502))
    vi.mocked(awsControlApi.driveUpload).mockResolvedValue({ uploaded: true } as never)
    await drop([md('only.md')])
    expect((await screen.findByTestId('drive-upload-error')).textContent).toContain('only.md')
  })
})
