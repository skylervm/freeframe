import { beforeEach, describe, expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { VersionSwitcher } from '../version-switcher'
import { useReviewStore } from '@/stores/review-store'
import type { AssetVersion } from '@/types'

function makeVersion(versionNumber: number): AssetVersion {
  return {
    id: `v${versionNumber}`,
    asset_id: 'asset-1',
    version_number: versionNumber,
    processing_status: 'ready',
    created_by: 'user-1',
    created_at: '',
    deleted_at: null,
    files: [],
  } as unknown as AssetVersion
}

const versions = [makeVersion(1), makeVersion(3), makeVersion(2)]

async function openMenuLabels(): Promise<string[]> {
  const user = userEvent.setup()
  await user.click(screen.getByRole('button'))
  const menu = await screen.findByRole('menu')
  return within(menu)
    .getAllByRole('menuitem')
    .map((item) => item.querySelector('span')?.textContent ?? '')
}

describe('VersionSwitcher order', () => {
  beforeEach(() => {
    useReviewStore.getState().reset()
  })

  it('lists the newest version first on the review page while the trigger still shows the latest', async () => {
    render(<VersionSwitcher versions={versions} newestFirst />)

    expect(screen.getByRole('button')).toHaveTextContent('v3')
    expect(await openMenuLabels()).toEqual(['v3', 'v2', 'v1'])
  })

  it('keeps oldest first where newest-first is not asked for', async () => {
    render(<VersionSwitcher versions={versions} />)

    expect(screen.getByRole('button')).toHaveTextContent('v3')
    expect(await openMenuLabels()).toEqual(['v1', 'v2', 'v3'])
  })
})
