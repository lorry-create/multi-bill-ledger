/** Geometry for monetary bars sharing a truthful 0 baseline; input is integer fen. */
export function barsFromFen(values: readonly number[]) {
  if (!values.length || values.some(value => !Number.isSafeInteger(value))) return null;
  // Normalize before subtracting extremes to keep coordinates finite across the safe-integer domain.
  const magnitude = Math.max(1, ...values.map(value => Math.abs(value)));
  const scaled = values.map(value => value / magnitude);
  const minimum = Math.min(0, ...scaled);
  const maximum = Math.max(0, ...scaled);
  const extent = maximum - minimum || 1;
  const position = (value: number) => Math.max(0, Math.min(100, (value - minimum) / extent * 100));
  const zero = position(0);
  return {
    zero,
    allZero: values.every(value => value === 0),
    marks: scaled.map(value => {
      const point = position(value);
      return {
        left: Math.min(zero, point),
        width: Math.abs(point - zero),
        sign: value < 0 ? "negative" as const : value > 0 ? "positive" as const : "zero" as const,
      };
    }),
  };
}
