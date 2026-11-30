const RAW_TEXT = /<(script|style)\b[^>]*>[\s\S]*?<\/\1>|<!--[\s\S]*?-->/gi;
const TAG = /<[a-zA-Z][^\s/>]*((?:"[^"]*"|'[^']*'|[^>"'])*)>/g;
const ATTRIBUTE = /([^\s=/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;

export function repeatedIds(html: string): string[] {
  const seen = new Set<string>();
  const repeated = new Set<string>();
  for (const [, attributes = ''] of html.replace(RAW_TEXT, '').matchAll(TAG)) {
    for (const [, name = '', double, single, bare] of attributes.matchAll(ATTRIBUTE)) {
      if (name.toLowerCase() !== 'id') {
        continue;
      }
      const id = double ?? single ?? bare ?? '';
      if (seen.has(id)) {
        repeated.add(id);
      }
      seen.add(id);
    }
  }
  return [...repeated].sort();
}
