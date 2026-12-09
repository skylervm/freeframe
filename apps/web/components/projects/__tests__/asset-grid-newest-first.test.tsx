import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { Asset } from '@/types'

vi.mock('../appearance-popover', () => ({ AppearancePopover: () => null }))
vi.mock('../sort-popover', () => ({ SortPopover: () => null }))
vi.mock('../folder-card', () => ({ FolderCard: () => null }))
vi.mock('../move-to-dialog', () => ({ MoveToDialog: () => null }))
vi.mock('../asset-card', () => ({
  AssetCard: ({ asset }: { asset: Asset }) => <div data-testid="asset-card">{asset.name}</div>,
}))

const STORAGE_KEY = 'freeframe-view-settings'

function makeAsset(name: string, createdAt: string, updatedAt: string): Asset {
  return {
    id: name,
    project_id: 'project-1',
    name,
    description: null,
    asset_type: 'video',
    status: 'draft',
    rating: null,
    assignee_id: null,
    folder_id: null,
    due_date: null,
    keywords: [],
    created_by: 'user-1',
    created_at: createdAt,
    updated_at: updatedAt,
    deleted_at: null,
  }
}

// Names sort A, B, C and updated_at runs the other way, so only a created_at sort gives C, B, A.
const assets = [
  makeAsset('A oldest upload', '2026-12-01T00:00:00Z', '2026-12-08T00:00:00Z'),
  makeAsset('C newest upload', '2026-12-03T00:00:00Z', '2026-12-03T00:00:00Z'),
  makeAsset('B middle upload', '2026-12-02T00:00:00Z', '2026-12-07T00:00:00Z'),
]

async function loadWithSavedSettings(saved: object | null) {
  if (saved) window.localStorage.setItem(STORAGE_KEY, JSON.stringify(saved))
  vi.resetModules()
  const { useViewStore } = await import('@/stores/view-store')
  const { AssetGrid } = await import('../asset-grid')
  return { useViewStore, AssetGrid }
}

describe('project videos list newest first', () => {
  beforeEach(() => window.localStorage.clear())
  afterEach(() => window.localStorage.clear())

  it('resets a sort saved before newest-first and lists videos by upload time, newest first', async () => {
    const { useViewStore, AssetGrid } = await loadWithSavedSettings({
      state: { sortKey: 'name', sortDirection: 'asc', layout: 'grid', cardSize: 'L' },
      version: 0,
    })

    expect(useViewStore.getState().sortKey).toBe('date')
    expect(useViewStore.getState().sortDirection).toBe('desc')
    // Other saved settings survive the reset.
    expect(useViewStore.getState().cardSize).toBe('L')

    render(<AssetGrid assets={assets} projectId="project-1" />)
    expect(screen.getAllByTestId('asset-card').map((card) => card.textContent)).toEqual([
      'C newest upload',
      'B middle upload',
      'A oldest upload',
    ])
  })

  it('uses newest first for a browser with no saved settings', async () => {
    const { AssetGrid } = await loadWithSavedSettings(null)

    render(<AssetGrid assets={assets} projectId="project-1" />)
    expect(screen.getAllByTestId('asset-card').map((card) => card.textContent)).toEqual([
      'C newest upload',
      'B middle upload',
      'A oldest upload',
    ])
  })

  it('keeps a sort chosen after the reset', async () => {
    const { useViewStore, AssetGrid } = await loadWithSavedSettings({
      state: { sortKey: 'name', sortDirection: 'asc' },
      version: 1,
    })

    expect(useViewStore.getState().sortKey).toBe('name')
    render(<AssetGrid assets={assets} projectId="project-1" />)
    expect(screen.getAllByTestId('asset-card').map((card) => card.textContent)).toEqual([
      'A oldest upload',
      'B middle upload',
      'C newest upload',
    ])
  })
})
