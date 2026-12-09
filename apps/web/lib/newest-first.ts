interface Created {
  id: string
  created_at: string
}

/** Newest created first. Ties fall back to id so the order does not shift between loads. */
export function sortNewestFirst<T extends Created>(items: readonly T[]): T[] {
  return [...items].sort((a, b) => {
    const byCreated = new Date(b.created_at).getTime() - new Date(a.created_at).getTime()
    return byCreated !== 0 ? byCreated : a.id.localeCompare(b.id)
  })
}
