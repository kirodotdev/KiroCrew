/** Poll cadence while the gateway is downloading the KAS engine. */
export const KAS_ENGINE_INSTALL_POLL_MS = 2_000
/**
 * Poll cadence otherwise, so a download a chat started is noticed. The status
 * read is a config read and a directory stat in the gateway: no network.
 */
export const KAS_ENGINE_IDLE_POLL_MS = 20_000
