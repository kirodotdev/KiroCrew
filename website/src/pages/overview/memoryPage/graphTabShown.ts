import { createContext } from 'react'

/** Whether the memory page shows its Graph tab now. The page keeps a visited tab
 *  mounted while another one shows, so coming back to Graph is not a new mount;
 *  the graph reads this to treat the return as an open. Outside the page: shown. */
export const GraphTabShown = createContext(true)
