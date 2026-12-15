import { describe, expect, it } from 'vitest'

import { normalizeListedOrigin, normalizeLocalOrigin, previewAllowsUrl, urlHostPort } from '../utils/localPreviewOrigins'

/**
 * The Preview tab's allowlist rule, shared by Settings and the panel. The IPv6
 * case is the one that went wrong: the URL API already brackets `[::1]`, and a
 * second pair (`[[::1]]:5173`) never matched a configured `[::1]:5173`.
 */
describe('previewAllowsUrl', () => {
  const origins = ['localhost:5173', '127.0.0.1:4200', '[::1]:5173']

  it('admits each loopback spelling the list names, on its port', () => {
    expect(previewAllowsUrl('http://localhost:5173/app', origins)).toBe(true)
    expect(previewAllowsUrl('http://127.0.0.1:4200/', origins)).toBe(true)
    expect(previewAllowsUrl('http://[::1]:5173/', origins)).toBe(true)
  })

  it('refuses another port, another host, a non-web scheme', () => {
    expect(previewAllowsUrl('http://localhost:3000/', origins)).toBe(false)
    expect(previewAllowsUrl('http://[::1]:4200/', origins)).toBe(false)
    expect(previewAllowsUrl('http://localhost.evil.com:5173/', origins)).toBe(false)
    expect(previewAllowsUrl('file:///etc/passwd', origins)).toBe(false)
    expect(previewAllowsUrl('not a url', origins)).toBe(false)
  })

  it('fills in the scheme default port', () => {
    expect(previewAllowsUrl('http://localhost/', ['localhost:80'])).toBe(true)
    expect(previewAllowsUrl('https://127.0.0.1/', ['127.0.0.1:443'])).toBe(true)
  })
})

describe('normalizeLocalOrigin', () => {
  it('keeps the three loopback spellings and a pasted dev-server URL', () => {
    expect(normalizeLocalOrigin(' LOCALHOST:5173 ')).toBe('localhost:5173')
    expect(normalizeLocalOrigin('http://127.0.0.1:4200/')).toBe('127.0.0.1:4200')
    expect(normalizeLocalOrigin('http://[::1]:5173')).toBe('[::1]:5173')
  })
  it('fills in the scheme default port of a pasted URL', () => {
    expect(normalizeLocalOrigin('http://localhost:80/')).toBe('localhost:80')
    expect(normalizeLocalOrigin('https://localhost:443/')).toBe('localhost:443')
    expect(normalizeLocalOrigin('http://localhost')).toBe('localhost:80')
    expect(normalizeLocalOrigin('https://127.0.0.1/')).toBe('127.0.0.1:443')
    expect(normalizeLocalOrigin('http://[::1]/')).toBe('[::1]:80')
  })
  it('keeps the Preview tab loopback-only: a dev name is not a local origin here', () => {
    expect(normalizeLocalOrigin('myapp.test:80')).toBeNull()
  })
  it('refuses what the gateway would drop', () => {
    expect(normalizeLocalOrigin('localhost:0')).toBeNull()
    expect(normalizeLocalOrigin('localhost:70000')).toBeNull()
    expect(normalizeLocalOrigin('http://localhost:5173/path')).toBeNull()
    expect(normalizeLocalOrigin('0.0.0.0:5173')).toBeNull()
  })
})

/** The gateway's `BROWSER_LOCAL_ORIGIN_PATTERN` examples (test_config_browser_section.py). */
describe('normalizeListedOrigin', () => {
  it('keeps the loopback spellings and an owner-typed dev name with a port', () => {
    expect(normalizeListedOrigin('localhost:5173')).toBe('localhost:5173')
    expect(normalizeListedOrigin(' MyApp.Test:80 ')).toBe('myapp.test:80')
    expect(normalizeListedOrigin('app.lvh.me:3000')).toBe('app.lvh.me:3000')
    expect(normalizeListedOrigin('kubernetes.docker.internal:6443')).toBe('kubernetes.docker.internal:6443')
    expect(normalizeListedOrigin('devbox:8080')).toBe('devbox:8080')
    expect(normalizeListedOrigin('http://myapp.test/')).toBe('myapp.test:80')
  })
  it('refuses a name without a port, a wildcard, an IP spelling or *.localhost', () => {
    for (const bad of ['myapp.test', '*.test:80', 'app.localhost:5173', '127.0.0.2:80', '0x7f000001:80',
      '0.0.0.0:80', 'myapp.test:0', 'myapp.test:70000', 'my_app.test:80', 'myapp-.test:80',
      'http://myapp.test/path']) {
      expect(normalizeListedOrigin(bad), bad).toBeNull()
    }
  })
  it('keeps an RFC 1918 address with a port, for the agent browser only', () => {
    expect(normalizeListedOrigin('10.0.0.1:80')).toBe('10.0.0.1:80')
    expect(normalizeListedOrigin('http://10.0.0.1/')).toBe('10.0.0.1:80')
    expect(normalizeListedOrigin('172.31.255.254:8443')).toBe('172.31.255.254:8443')
    expect(normalizeListedOrigin('192.168.0.1:443')).toBe('192.168.0.1:443')
    for (const bad of ['10.0.0.1', '010.0.0.1:80', '10.0.0.256:80', '169.254.169.254:80', '100.64.0.1:80',
      '172.32.0.1:80', '8.8.8.8:80', '10.0.0.1:0']) {
      expect(normalizeListedOrigin(bad), bad).toBeNull()
    }
    expect(normalizeLocalOrigin('10.0.0.1:80')).toBeNull()
    expect(previewAllowsUrl('http://10.0.0.1/', ['10.0.0.1:80'])).toBe(false)
  })
  it('a listed dev name is never framed by the Preview tab', () => {
    expect(previewAllowsUrl('http://myapp.test/', ['myapp.test:80'])).toBe(false)
    expect(previewAllowsUrl('http://localhost:5173/', ['myapp.test:80', 'localhost:5173'])).toBe(true)
  })
})

describe('urlHostPort', () => {
  it('names the port the URL really uses, so the Allow action adds an entry that admits it', () => {
    expect(urlHostPort(new URL('http://localhost/app'))).toBe('localhost:80')
    expect(urlHostPort(new URL('https://localhost:443/app'))).toBe('localhost:443')
    expect(urlHostPort(new URL('http://localhost:5173/'))).toBe('localhost:5173')
    expect(urlHostPort(new URL('http://[::1]:8080/'))).toBe('[::1]:8080')
    const url = 'http://localhost:80/dev'
    expect(previewAllowsUrl(url, [normalizeLocalOrigin(urlHostPort(new URL(url)))!])).toBe(true)
  })
})
