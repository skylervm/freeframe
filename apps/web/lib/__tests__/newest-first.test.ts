import { describe, expect, it } from 'vitest'
import { sortNewestFirst } from '../newest-first'

describe('sortNewestFirst', () => {
  it('lists projects newest created first without changing the input', () => {
    const projects = [
      { id: 'ep3', created_at: '2026-11-01T10:00:00Z' },
      { id: 'ep5', created_at: '2026-12-05T10:00:00Z' },
      { id: 'ep4', created_at: '2026-11-20T10:00:00Z' },
    ]

    expect(sortNewestFirst(projects).map((project) => project.id)).toEqual(['ep5', 'ep4', 'ep3'])
    expect(projects.map((project) => project.id)).toEqual(['ep3', 'ep5', 'ep4'])
  })

  it('breaks a tie on id so the order is stable between loads', () => {
    const sameTime = '2026-12-05T10:00:00Z'
    const projects = [
      { id: 'b', created_at: sameTime },
      { id: 'a', created_at: sameTime },
    ]

    expect(sortNewestFirst(projects).map((project) => project.id)).toEqual(['a', 'b'])
  })
})
