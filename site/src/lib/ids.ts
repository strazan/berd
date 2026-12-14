// The contents of scripts, styles and comments are not markup, but a script's
// own tag can carry an id.
const RAW_TEXT = /(<(script|style)\b[^>]*>)[\s\S]*?(<\/\2>)|<!--[\s\S]*?-->/gi;
const TAG = /<[a-zA-Z][^\s/>]*((?:"[^"]*"|'[^']*'|[^>"'])*)>/g;
const ATTRIBUTE = /([^\s=/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?/g;

export function repeatedIds(html: string): string[] {
  const seen = new Set<string>();
  const repeated = new Set<string>();
  for (const [, attributes = ''] of html.replace(RAW_TEXT, '$1$3').matchAll(TAG)) {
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
