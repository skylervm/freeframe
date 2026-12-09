import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { Project } from '@/types'

const projectRows = [
  { id: 'ep3', name: 'Program EP3', created_by: 'me', created_at: '2026-11-01T10:00:00Z' },
  { id: 'ep5', name: 'Program EP5', created_by: 'me', created_at: '2026-12-05T10:00:00Z' },
  { id: 'ep4', name: 'Program EP4', created_by: 'me', created_at: '2026-11-20T10:00:00Z' },
] as unknown as Project[]

vi.mock('swr', () => ({
  default: () => ({ data: projectRows, isLoading: false, mutate: vi.fn() }),
}))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/stores/auth-store', () => ({ useAuthStore: () => ({ user: { id: 'me' } }) }))
vi.mock('@/hooks/use-page-title', () => ({ usePageTitle: () => undefined }))
vi.mock('@/components/projects/project-card', () => ({
  ProjectCard: ({ project }: { project: Project }) => <div data-testid="project-card">{project.name}</div>,
}))
vi.mock('@/components/projects/project-folder-controls', () => ({
  ProjectFolderControls: ({ projects }: { projects: Project[] }) => (
    <div data-testid="folder-controls" data-order={projects.map((project) => project.id).join(',')} />
  ),
}))

describe('Projects page order', () => {
  it('hands folders and lists the newest project first', async () => {
    const { default: ProjectsPage } = await import('../page')
    render(<ProjectsPage />)

    expect(screen.getByTestId('folder-controls').dataset.order).toBe('ep5,ep4,ep3')
    expect(screen.getAllByTestId('project-card').map((card) => card.textContent)).toEqual([
      'Program EP5',
      'Program EP4',
      'Program EP3',
    ])
  })
})
