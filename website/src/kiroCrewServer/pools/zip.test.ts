import { describe, expect, it } from 'vitest'
import { zipFiles } from './zip'

const u32 = (b: Uint8Array, at: number) => new DataView(b.buffer, b.byteOffset).getUint32(at, true)
const u16 = (b: Uint8Array, at: number) => new DataView(b.buffer, b.byteOffset).getUint16(at, true)

describe('zipFiles', () => {
  it('stores each file with its CRC and a central directory that finds it', () => {
    const zip = zipFiles([{ path: 'a.txt', content: 'hello' }, { path: 'dir/b.txt', content: '' }], 'chart')
    expect(u32(zip, 0)).toBe(0x04034b50)
    expect(u32(zip, 14)).toBe(0x3610a686) // crc32("hello")
    expect(new TextDecoder().decode(zip.slice(30, 30 + 11))).toBe('chart/a.txt')
    const end = zip.length - 22
    expect(u32(zip, end)).toBe(0x06054b50)
    expect(u16(zip, end + 10)).toBe(2)
    const dirAt = u32(zip, end + 16)
    expect(u32(zip, dirAt)).toBe(0x02014b50)
    expect(u32(zip, dirAt + 42)).toBe(0)
  })
})
