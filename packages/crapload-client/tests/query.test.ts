import { describe, expect, it } from 'bun:test'
import { QueryClient, serializeQueryKey, useMutation } from '../src/runtime/query'

describe('QueryClient', () => {
  it('serializes query keys deterministically', () => {
    const a = serializeQueryKey('items.list', { page: 1, tag: 'alpha' })
    const b = serializeQueryKey('items.list', { tag: 'alpha', page: 1 })
    expect(a).toBe(b)
  })

  it('caches query results within staleTime and deduplicates in-flight fetches', async () => {
    let calls = 0
    const client = new QueryClient({
      staleTime: 60_000,
    })

    const key = serializeQueryKey('items.list', { page: 1 })
    const fetcher = async () => {
      calls += 1
      await Promise.resolve()
      return { count: calls }
    }

    const [r1, r2] = await Promise.all([
      client.fetchQuery(key, fetcher, { tags: ['items'] }),
      client.fetchQuery(key, fetcher, { tags: ['items'] }),
    ])

    expect(calls).toBe(1)
    expect(r1).toEqual(r2)

    const r3 = await client.fetchQuery(key, fetcher, { tags: ['items'] })
    expect(calls).toBe(1)
    expect(r3).toEqual(r1)
  })

  it('supports setQueryData and tag invalidation', async () => {
    let calls = 0
    const client = new QueryClient({
      staleTime: 60_000,
    })

    const profileKey = serializeQueryKey('profile')
    client.setQueryData(profileKey, { version: 0 })
    expect(client.getQueryData(profileKey)).toEqual({ version: 0 })

    const projectsKey = serializeQueryKey('projects.list')
    const fetcher = async () => {
      calls += 1
      return { version: calls }
    }

    await client.fetchQuery(projectsKey, fetcher, { tags: ['projects'] })
    expect(calls).toBe(1)

    client.invalidateQueries(['projects'])
    const fresh = await client.fetchQuery(projectsKey, fetcher, { tags: ['projects'] })
    expect(calls).toBe(2)
    expect(fresh).toEqual({ version: 2 })
  })

  it('useMutation runs optimistic updates and invalidates matching tags', async () => {
    let fetches = 0
    const client = new QueryClient({ staleTime: 60_000 })
    const listKey = serializeQueryKey('notes.list')

    await client.fetchQuery(
      listKey,
      async () => {
        fetches += 1
        return [{ id: '1', title: 'Initial' }]
      },
      { tags: ['notes'] },
    )

    const { mutateAsync, data, isPending } = useMutation(
      async (vars: { title: string }) => ({ id: '2', title: vars.title }),
      {
        queryClient: client,
        invalidateTags: ['notes'],
        onMutate(vars) {
          const prev = client.getQueryData<Array<{ id: string; title: string }>>(listKey) ?? []
          client.setQueryData(listKey, [...prev, { id: 'temp', title: vars.title }])
          return { prev }
        },
      },
    )

    expect(isPending.value).toBe(false)
    const created = await mutateAsync({ title: 'Added' })
    expect(created).toEqual({ id: '2', title: 'Added' })
    expect(data.value).toEqual({ id: '2', title: 'Added' })
    expect(isPending.value).toBe(false)

    // Invalidated cache should trigger a fresh fetch on next fetchQuery
    await client.fetchQuery(
      listKey,
      async () => {
        fetches += 1
        return [{ id: '1', title: 'Initial' }, created]
      },
      { tags: ['notes'] },
    )
    expect(fetches).toBe(2)
  })
})
