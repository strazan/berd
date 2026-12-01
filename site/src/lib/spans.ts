const MINUTE = 60;

export function clock(seconds: number): string {
  const minutes = Math.floor(seconds / MINUTE);
  const rest = Math.round(seconds - minutes * MINUTE);
  if (minutes === 0) {
    return `${String(rest)} s`;
  }
  return rest === 0 ? `${String(minutes)} min` : `${String(minutes)} min ${String(rest)} s`;
}

export function timesAsLong(seconds: number, beside: number): string {
  return `${(seconds / beside).toFixed(1)}×`;
}
