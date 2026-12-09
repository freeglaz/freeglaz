// A background tinted with a theme colour. The theme's colours are CSS variables, which the
// Tailwind opacity modifiers (bg-warn/10…) cannot tint: they produce no rule at all.
export const tint = (cssVar, pct) => ({ background: `color-mix(in oklch, var(${cssVar}) ${pct}%, transparent)` });
