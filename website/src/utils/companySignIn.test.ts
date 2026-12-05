import { beforeEach, describe, expect, it } from 'vitest'
import {
  COMPANY_SIGN_IN_CONFIRMED_KEY,
  COMPANY_SIGN_IN_REGION_KEY,
  COMPANY_SIGN_IN_URL_KEY,
  forgetCompanySignIn,
  initialCompanySignIn,
  readCompanySignIn,
  rememberCompanySignIn,
  sameCompanyPortal,
} from './companySignIn'

describe('company sign-in persistence', () => {
  beforeEach(() => {
    localStorage.removeItem(COMPANY_SIGN_IN_URL_KEY)
    localStorage.removeItem(COMPANY_SIGN_IN_REGION_KEY)
  })

  it('remembers a scheme-less URL with implicit HTTPS', () => {
    rememberCompanySignIn(' example.awsapps.com/start ', ' eu-west-1 ')
    expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBe('https://example.awsapps.com/start')
    expect(readCompanySignIn()).toEqual({
      startUrl: 'https://example.awsapps.com/start',
      region: 'eu-west-1',
    })
  })

  it.each([
    'https://example.awsapps.com/start',
    'http://example.awsapps.com/start',
    'HTTPS://example.awsapps.com/start',
    'custom+v1.2://example.awsapps.com/start',
  ])('leaves an explicit scheme unchanged: %s', startUrl => {
    rememberCompanySignIn(startUrl, '')
    expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBe(startUrl)
    expect(readCompanySignIn().startUrl).toBe(startUrl)
  })

  it('reads legacy scheme-less URLs with implicit HTTPS', () => {
    localStorage.setItem(COMPANY_SIGN_IN_URL_KEY, 'example.awsapps.com/start')
    expect(readCompanySignIn().startUrl).toBe('https://example.awsapps.com/start')
  })

  it.each(['', '   '])('does not save an empty URL: %s', startUrl => {
    rememberCompanySignIn(startUrl, 'eu-west-1')
    expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBeNull()
    expect(localStorage.getItem(COMPANY_SIGN_IN_REGION_KEY)).toBeNull()
    expect(readCompanySignIn()).toEqual({ startUrl: '', region: '' })
  })
})

describe('the company sign-in form starts with', () => {
  beforeEach(() => {
    localStorage.removeItem(COMPANY_SIGN_IN_URL_KEY)
    localStorage.removeItem(COMPANY_SIGN_IN_REGION_KEY)
    localStorage.removeItem(COMPANY_SIGN_IN_CONFIRMED_KEY)
  })

  const SERVER = { start_url: 'https://server-org.awsapps.com/start', region: 'us-east-1' }
  const SERVER_PAIR = { startUrl: SERVER.start_url, region: SERVER.region }

  it('the gateway default when this browser submitted nothing', () => {
    expect(initialCompanySignIn(SERVER)).toEqual({
      startUrl: 'https://server-org.awsapps.com/start',
      region: 'us-east-1',
      fromDefault: true,
    })
  })

  it('a pair a sign-in confirmed on this browser, region included, over the gateway default', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', '', { confirmed: true })
    expect(initialCompanySignIn(SERVER)).toEqual({
      startUrl: 'https://mine.awsapps.com/start',
      region: '',
      fromDefault: false,
    })
  })

  it('the gateway default over a remembered pair no sign-in confirmed', () => {
    rememberCompanySignIn('https://typo.awsapps.com/start', 'eu-west-1')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('the gateway default when the confirmed URL is another portal than the remembered one', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', '', { confirmed: true })
    rememberCompanySignIn('https://typo.awsapps.com/start', '')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('an unconfirmed remembered pair when the gateway has no default', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1')
    expect(initialCompanySignIn(undefined)).toEqual({
      startUrl: 'https://mine.awsapps.com/start',
      region: 'eu-west-1',
      fromDefault: false,
    })
  })

  it('the gateway default once the refused remembered portal is forgotten', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    forgetCompanySignIn('mine.awsapps.com')
    expect(localStorage.getItem(COMPANY_SIGN_IN_URL_KEY)).toBeNull()
    expect(localStorage.getItem(COMPANY_SIGN_IN_REGION_KEY)).toBeNull()
    expect(localStorage.getItem(COMPANY_SIGN_IN_CONFIRMED_KEY)).toBeNull()
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('the gateway default when the remembered Region is not the one a sign-in confirmed', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-north-9')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('the remembered pair when AWS refused the same URL with another Region', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    forgetCompanySignIn('https://mine.awsapps.com/start', 'eu-north-9')
    expect(initialCompanySignIn(SERVER)).toEqual({
      startUrl: 'https://mine.awsapps.com/start',
      region: 'eu-west-1',
      fromDefault: false,
    })
  })

  it('the gateway default once AWS refused the remembered pair itself', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    forgetCompanySignIn('https://mine.awsapps.com/start', ' eu-west-1 ')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it.each([
    ['another Region', 'https://mine.awsapps.com/start', 'eu-north-9'],
    ['another portal', 'https://other.awsapps.com/start', 'eu-west-1'],
  ])('the gateway default when an unconfirmed write of %s came between, even if the confirmed pair is written again', (_, url, region) => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    rememberCompanySignIn(url, region)
    expect(localStorage.getItem(COMPANY_SIGN_IN_CONFIRMED_KEY)).toBeNull()
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('the gateway default when an unconfirmed write spells the confirmed portal another way', () => {
    rememberCompanySignIn('https://mine.awsapps.com', 'eu-west-1', { confirmed: true })
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('a confirmed pair stays confirmed when an unconfirmed write repeats it', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    rememberCompanySignIn('mine.awsapps.com/start', ' eu-west-1 ')
    expect(initialCompanySignIn(SERVER)).toEqual({
      startUrl: 'https://mine.awsapps.com/start',
      region: 'eu-west-1',
      fromDefault: false,
    })
  })

  it('no confirmation left once AWS refused the URL itself', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    forgetCompanySignIn('https://mine.awsapps.com/start')
    expect(localStorage.getItem(COMPANY_SIGN_IN_CONFIRMED_KEY)).toBeNull()
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('the gateway default when the confirmed record cannot be read', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', '')
    localStorage.setItem(COMPANY_SIGN_IN_CONFIRMED_KEY, 'https://mine.awsapps.com/start')
    expect(initialCompanySignIn(SERVER)).toEqual({ ...SERVER_PAIR, fromDefault: true })
  })

  it('the remembered pair when another portal was refused', () => {
    rememberCompanySignIn('https://mine.awsapps.com/start', 'eu-west-1', { confirmed: true })
    forgetCompanySignIn('https://other.awsapps.com/start')
    expect(initialCompanySignIn(SERVER)).toEqual({
      startUrl: 'https://mine.awsapps.com/start',
      region: 'eu-west-1',
      fromDefault: false,
    })
  })

  it.each([undefined, { start_url: '', region: 'us-east-1' }])(
    'nothing when neither has a URL: %j',
    fallback => {
      expect(initialCompanySignIn(fallback)).toEqual({ startUrl: '', region: '', fromDefault: false })
    },
  )
})

const PORTAL_VARIANTS = [
  'example.awsapps.com',
  'https://example.awsapps.com',
  'https://example.awsapps.com/',
  'https://example.awsapps.com/start',
  ' HTTPS://EXAMPLE.awsapps.com/START/ ',
  'example.awsapps.com/start///',
]

describe('sameCompanyPortal', () => {
  it.each(PORTAL_VARIANTS)('matches equivalent portal forms for %s in both directions', portal => {
    for (const other of PORTAL_VARIANTS) {
      expect(sameCompanyPortal(portal, other)).toBe(true)
      expect(sameCompanyPortal(other, portal)).toBe(true)
    }
  })

  it.each([
    ['https://example.awsapps.com', 'https://other.awsapps.com/start'],
    ['https://example.awsapps.com/start', 'https://example.awsapps.com/custom'],
    ['', 'https://example.awsapps.com/start'],
    ['https://example.awsapps.com/start', ''],
    ['', ''],
    ['   ', '   '],
  ])('rejects distinct or empty portals: %s and %s', (a, b) => {
    expect(sameCompanyPortal(a, b)).toBe(false)
  })
})
