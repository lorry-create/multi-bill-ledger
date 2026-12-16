// Amounts stay in fen. Round the axis up, never the value of a bar.
export function trendScale(peak: number) {
  if (peak <= 0) return { ceiling: 1, ticks: [0] };
  const unit = 10 ** Math.max(0, Math.floor(Math.log10(peak / 4)));
  const step = Math.ceil([1, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8, 10]
    .find(n => n * unit >= peak / 4)! * unit);
  const count = Math.ceil(peak / step);
  return {
    ceiling: count * step,
    ticks: Array.from({ length: count + 1 }, (_, i) => (count - i) * step),
  };
}

// Paths share a 180 × 180 viewBox. Angles start at 12 o’clock.
export function ringPath(offset: number, percent: number) {
  const outer = 81;
  const inner = 52;
  if (percent >= 100) {
    return [outer, inner].map(r =>
      `M90 ${90-r}a${r} ${r} 0 1 1 0 ${2*r}a${r} ${r} 0 1 1 0 ${-2*r}Z`,
    ).join(" ");
  }
  const span = percent * Math.PI / 50;
  const start = offset * Math.PI / 50;
  const end = start + span;
  // Limit both the gutter and the corner radius to keep small slices visible.
  const gap = Math.min(1.45, span * inner * .08);
  const corner = Math.min(3.2, span * inner * .24);
  const point = (r: number, angle: number) =>
    `${90 + r * Math.sin(angle)} ${90 - r * Math.cos(angle)}`;
  const arc = (r: number, direction: 1 | -1) => {
    const a = direction === 1 ? start : end;
    const b = direction === 1 ? end : start;
    const inset = (gap + corner) / r;
    const edge = r - direction * corner;
    return [
      point(edge, a + direction * gap / edge),
      "Q", point(r, a + direction * gap/r), point(r, a + direction * inset),
      "A", r, r, 0, Number(span - 2*inset > Math.PI), Number(direction === 1),
      point(r, b - direction * inset),
      "Q", point(r, b - direction * gap/r), point(edge, b - direction * gap / edge),
    ].join(" ");
  };
  return `M${arc(outer, 1)} L${arc(inner, -1)} Z`;
}
