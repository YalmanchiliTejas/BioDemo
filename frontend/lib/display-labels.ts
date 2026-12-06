const acronyms: Record<string, string> = { qa: 'QA', msat: 'MSAT', smtp: 'SMTP', url: 'URL', id: 'ID', api: 'API', cdmo: 'CDMO', llm: 'LLM' };

export function displayLabel(value: string | null | undefined) {
  return value?.split('_').map(word => acronyms[word] ?? word.charAt(0).toUpperCase() + word.slice(1)).join(' ') ?? 'Unknown';
}

export const roleLabel = (role: string) => role === 'admin' ? 'Administrator' : displayLabel(role);

export function displayIdentity(value: unknown, fallback: string) {
  if (typeof value !== 'string' || !value.trim()) return fallback;
  return /^(?:[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}|[\da-f]{32})$/i.test(value.trim()) ? fallback : value;
}
