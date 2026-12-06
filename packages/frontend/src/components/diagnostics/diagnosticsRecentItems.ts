import {
  fetchDiagnosticsRecent,
  type DiagnosticsRecentItem,
} from '../../api/bff'

export function diagnosticsByNewestFirst(list: DiagnosticsRecentItem[]): DiagnosticsRecentItem[] {
  return [...list].sort((a, b) => b.capturedAt.localeCompare(a.capturedAt))
}

export async function loadDiagnosticsRecentItems(): Promise<DiagnosticsRecentItem[]> {
  const response = await fetchDiagnosticsRecent()
  return response.items
}

export function formatAllDiagnosticsItems(items: DiagnosticsRecentItem[]): string {
  return JSON.stringify(
    {
      items: diagnosticsByNewestFirst(items).map((item) => ({
        capturedAt: item.capturedAt,
        summary: item.summary,
        diagnostics: item.diagnostics,
      })),
    },
    null,
    2
  )
}
