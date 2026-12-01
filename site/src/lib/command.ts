export function commandParts(line: string): string[] {
  return line.split(' ').reduce<string[]>((kept, word) => {
    const before = kept.at(-1);
    const takesValue =
      before?.startsWith('--') && !before.includes(' ') && word !== '' && !word.startsWith('-');
    return takesValue ? [...kept.slice(0, -1), `${before} ${word}`] : [...kept, word];
  }, []);
}
