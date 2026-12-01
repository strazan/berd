const MINUTE = 60;

export function clock(seconds: number): string {
  const whole = Math.round(seconds);
  const minutes = Math.floor(whole / MINUTE);
  const rest = whole % MINUTE;
  if (minutes === 0) {
    return `${String(rest)} s`;
  }
  return rest === 0 ? `${String(minutes)} min` : `${String(minutes)} min ${String(rest)} s`;
}

export function timesAsLong(seconds: number, beside: number): string {
  return `${(seconds / beside).toFixed(1)}×`;
}
