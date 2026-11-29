import { describe, expect, it } from 'bun:test'
import { applyJsonPatch } from '../src/runtime/live'

describe('applyJsonPatch', () => {
  it('applies RFC 6902 add, replace, and remove operations immutably', () => {
    const initial = {
      count: 1,
      items: ['a', 'b'],
      meta: { title: 'Draft', obsolete: true },
    }

    const next = applyJsonPatch(initial, [
      { op: 'replace', path: '/count', value: 2 },
      { op: 'add', path: '/items/-', value: 'c' },
      { op: 'remove', path: '/meta/obsolete' },
      { op: 'replace', path: '/meta/title', value: 'Published' },
    ])

    expect(next).toEqual({
      count: 2,
      items: ['a', 'b', 'c'],
      meta: { title: 'Published' },
    })
    expect(initial).toEqual({
      count: 1,
      items: ['a', 'b'],
      meta: { title: 'Draft', obsolete: true },
    })
  })

  it('handles move and copy operations', () => {
    const initial = { a: { x: 10 }, b: {} as Record<string, unknown> }
    const next = applyJsonPatch(initial, [
      { op: 'copy', from: '/a/x', path: '/b/xCopy' },
      { op: 'move', from: '/a/x', path: '/b/xMoved' },
    ])

    expect(next).toEqual({
      a: {},
      b: { xCopy: 10, xMoved: 10 },
    })
  })
})
