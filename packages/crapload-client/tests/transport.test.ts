import { describe, expect, it } from 'bun:test'
import { CraploadTransport, CraploadTransportError } from '../src/runtime/transport'

describe('CraploadTransport HTTP helpers', () => {
  it('sends JSON payloads with CSRF header when cookie is present', async () => {
    const calls: Array<{
      url: string
      method: string
      headers: Record<string, string>
      body: string | null
    }> = []
    const g = globalThis as Record<string, unknown>
    const origWindow = g.window
    const origDocument = g.document
    g.window = {
      location: { protocol: 'https:', host: 'app.test' },
      addEventListener() {},
      removeEventListener() {},
    }
    g.document = {
      cookie: 'csrftoken=csrf-secret-123; other=1',
    }

    try {
      const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit) => {
        const headers: Record<string, string> = {}
        if (init?.headers) {
          new Headers(init.headers).forEach((v, k) => {
            headers[k.toLowerCase()] = v
          })
        }
        calls.push({
          url: String(input),
          method: init?.method ?? 'GET',
          headers,
          body: typeof init?.body === 'string' ? init.body : null,
        })
        return new Response(JSON.stringify({ ok: true, id: '42' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      const transport = new CraploadTransport({
        autoConnect: false,
        fetchImpl: fetchImpl as typeof fetch,
      })

      const res = await transport.post<{ ok: boolean; id: string }>('/api/projects', {
        name: 'Alpha',
      })

      expect(res).toEqual({ ok: true, id: '42' })
      expect(calls).toHaveLength(1)
      expect(calls[0]?.method).toBe('POST')
      expect(calls[0]?.headers['x-csrf-token']).toBe('csrf-secret-123')
      expect(calls[0]?.headers['content-type']).toContain('application/json')
      expect(calls[0]?.body).toBe(JSON.stringify({ name: 'Alpha' }))
    } finally {
      ;(globalThis as Record<string, unknown>).window = origWindow
      ;(globalThis as Record<string, unknown>).document = origDocument
    }
  })

  it('normalizes HTTP error responses', async () => {
    const fetchImpl = async () =>
      new Response(JSON.stringify({ error: 'Permission denied', code: 'forbidden' }), {
        status: 403,
        headers: { 'content-type': 'application/json' },
      })

    const transport = new CraploadTransport({
      autoConnect: false,
      fetchImpl: fetchImpl as typeof fetch,
    })

    try {
      await transport.get('/api/secret')
      expect.unreachable('Expected transport.get to throw')
    } catch (err) {
      expect(err).toBeInstanceOf(CraploadTransportError)
      expect((err as CraploadTransportError).status).toBe(403)
      expect((err as CraploadTransportError).message).toContain('Permission denied')
    }
  })
})
