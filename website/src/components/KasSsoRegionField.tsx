import SearchableSelect from './SearchableSelect'
import { portalRegion } from '../utils/portalRegion'
import { i18nT } from '../i18n/t'

const FROM_URL_ID = 'kas-sso-region-from-url'

// The Regions Kiro takes an IAM Identity Center in (kiro.dev/docs/enterprise/supported-regions),
// each with its place name's key.
// shortcut: a copy of that page; a Region missing here can still be typed.
const REGION_NAME_KEYS = {
  'us-east-1': 'components.kasLogin.sso_region_us_east_1',
  'us-east-2': 'components.kasLogin.sso_region_us_east_2',
  'us-west-1': 'components.kasLogin.sso_region_us_west_1',
  'us-west-2': 'components.kasLogin.sso_region_us_west_2',
  'us-gov-west-1': 'components.kasLogin.sso_region_us_gov_west_1',
  'us-gov-east-1': 'components.kasLogin.sso_region_us_gov_east_1',
  'ca-central-1': 'components.kasLogin.sso_region_ca_central_1',
  'sa-east-1': 'components.kasLogin.sso_region_sa_east_1',
  'eu-central-1': 'components.kasLogin.sso_region_eu_central_1',
  'eu-west-1': 'components.kasLogin.sso_region_eu_west_1',
  'eu-west-2': 'components.kasLogin.sso_region_eu_west_2',
  'eu-west-3': 'components.kasLogin.sso_region_eu_west_3',
  'eu-north-1': 'components.kasLogin.sso_region_eu_north_1',
  'ap-south-1': 'components.kasLogin.sso_region_ap_south_1',
  'ap-northeast-1': 'components.kasLogin.sso_region_ap_northeast_1',
  'ap-northeast-2': 'components.kasLogin.sso_region_ap_northeast_2',
  'ap-northeast-3': 'components.kasLogin.sso_region_ap_northeast_3',
  'ap-southeast-1': 'components.kasLogin.sso_region_ap_southeast_1',
  'ap-southeast-2': 'components.kasLogin.sso_region_ap_southeast_2',
} as const

/**
 * The company sign-in's optional Region: a list that also takes a typed name.
 * While *region* is empty it shows the Region the gateway will read from
 * *startUrl*, and says so. That one is only shown, never put in *region*, so the
 * sign-in is sent as if the field were empty and a chosen Region always stays.
 */
export default function KasSsoRegionField({ startUrl, region, onRegion, errorId }: {
  startUrl: string
  region: string
  onRegion: (region: string) => void
  /** The begin error's id while it names this field. */
  errorId?: string
}) {
  const fromUrl = region ? null : portalRegion(startUrl)
  const label = i18nT('components.kasLogin.sso_region_label')
  const regions = Object.entries(REGION_NAME_KEYS).map(([value, key]) => ({ value, label: value, sublabel: i18nT(key) }))
  return (
    <>
      <label className="mt-3 block text-[12px] font-medium text-text-strong" htmlFor="kas-sso-region">
        {label}
      </label>
      <SearchableSelect
        id="kas-sso-region"
        role="combobox"
        modal
        aria-label={label}
        aria-invalid={errorId ? true : undefined}
        aria-describedby={[fromUrl && FROM_URL_ID, errorId].filter(Boolean).join(' ') || undefined}
        // Nothing to clear while the URL supplies the Region.
        options={fromUrl ? regions : [{ value: '', label: i18nT('components.kasLogin.sso_region_not_set') }, ...regions]}
        value={fromUrl?.region ?? region}
        onChange={onRegion}
        searchPlaceholder={i18nT('components.kasLogin.sso_region_search')}
        customValueOption={typed => ({ label: i18nT('components.kasLogin.sso_region_use_typed', { region: typed }) })}
        className="mt-1 rounded-lg bg-bg text-[13px] text-text-strong aria-invalid:border-danger"
      />
      {/* One live region for both lines: a Region that appears while the URL is typed is announced. */}
      <p id={FROM_URL_ID} role="status" className="mt-1 text-[12px] leading-relaxed text-muted" data-testid="kas-login-sso-region-note">
        {!fromUrl
          ? i18nT('components.kasLogin.org_region_hint')
          : fromUrl.guessed
            ? i18nT('components.kasLogin.sso_region_govcloud_guess', { region: fromUrl.region, other: 'us-gov-east-1' })
            : i18nT('components.kasLogin.sso_region_from_url')}
      </p>
    </>
  )
}
