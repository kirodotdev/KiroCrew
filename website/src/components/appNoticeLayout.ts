/**
 * The box of a notice that App mounts above the routes in <main>.
 *
 * Desktop: the left edge is <main>'s own, where the chat sessions panel
 * starts, and the right edge keeps the 6px gutter the chat header and the
 * composer dock keep off the scrollbar (`right-1.5`). Phone: the edges of
 * the composer, which sits 16px in (`px-4`) from that 6px gutter.
 */
export const APP_NOTICE_CLASS = 'ml-4 mr-5.5 md:ml-0 md:mr-1.5 mt-4 mb-2'
