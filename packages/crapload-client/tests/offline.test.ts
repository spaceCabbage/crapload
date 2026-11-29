import { describe, expect, it } from 'bun:test'
import { OfflineQueue } from '../src/runtime/offline'

describe('OfflineQueue', () => {
  it('enqueues mutations with idempotency keys and replays them on flush', async () => {
    const sent: Array<{
      method: string
      params?: Record<string, unknown>
      idempotencyKey?: string
    }> = []

    const transport = {
      onReconnect() {
        return () => {}
      },
      async rpc(
        method: string,
        params?: Record<string, unknown>,
        opts?: { idempotencyKey?: string },
      ) {
        sent.push({ method, params, idempotencyKey: opts?.idempotencyKey })
        return { ok: true }
      },
    }

    const queue = new OfflineQueue({ transport: transport as never, maxAttempts: 3 })
    await queue.clear()

    const item = await queue.enqueue({
      method: 'notes.create',
      params: { title: 'Offline Note' },
      idempotencyKey: 'idem-note-1',
      invalidateTags: ['notes'],
    })

    expect(item.idempotencyKey).toBe('idem-note-1')
    expect(await queue.size()).toBe(1)
    const listed = await queue.list()
    expect(listed).toHaveLength(1)
    expect(listed[0]?.method).toBe('notes.create')

    const result = await queue.flush()
    expect(result).toEqual({ replayed: 1, failed: 0, remaining: 0 })
    expect(await queue.size()).toBe(0)
    expect(sent).toEqual([
      {
        method: 'notes.create',
        params: { title: 'Offline Note' },
        idempotencyKey: 'idem-note-1',
      },
    ])
  })

  it('drops entries that exceed maxAttempts when transport fails', async () => {
    const failingTransport = {
      onReconnect() {
        return () => {}
      },
      async rpc() {
        throw new Error('network down')
      },
    }

    const queue = new OfflineQueue({
      transport: failingTransport as never,
      maxAttempts: 2,
    })
    await queue.clear()

    await queue.enqueue({
      method: 'notes.delete',
      params: { id: '1' },
      idempotencyKey: 'idem-del-1',
    })

    const first = await queue.flush()
    expect(first).toEqual({ replayed: 0, failed: 0, remaining: 1 })
    expect(await queue.size()).toBe(1)

    const second = await queue.flush()
    expect(second).toEqual({ replayed: 0, failed: 1, remaining: 0 })
    expect(await queue.size()).toBe(0)
  })
})
