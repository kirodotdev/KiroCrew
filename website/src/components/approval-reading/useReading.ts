import { useQuery } from '@tanstack/react-query'
import { api } from '../../api/client'

/** The reading kept for one card. It never changes, and a failed or missing one
 *  leaves the card showing the command as sent. */
export const useReading = (id?: string) =>
  useQuery({ queryKey: ['approval-reading', id], queryFn: () => api.approvalReading(id!), enabled: !!id, staleTime: Infinity, retry: false }).data
