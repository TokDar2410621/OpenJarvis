import { motion, useReducedMotion } from 'motion/react';
import { cn } from '../../lib/utils';

type Tone = 'accent' | 'amber' | 'purple' | 'success' | 'error';

const TONE_VAR: Record<Tone, string> = {
  accent: 'var(--color-accent)',
  amber: 'var(--color-accent-amber)',
  purple: 'var(--color-accent-purple)',
  success: 'var(--color-success)',
  error: 'var(--color-error)',
};

interface HudGaugeProps {
  /** Valeur affichee. Bornee a [0, max] pour le trace de l'arc. */
  value: number;
  max?: number;
  /** Etiquette au-dessus du chiffre (CPU, RAM, DISQUE...). */
  label?: string;
  /** Suffixe colle au chiffre (%, Go, ms). */
  unit?: string;
  /** Diametre en pixels. 96 par defaut, 132 pour une jauge de tete. */
  size?: number;
  tone?: Tone;
  /** Texte secondaire sous le chiffre. */
  caption?: string;
  className?: string;
}

/**
 * Jauge circulaire d'instrumentation : arc partiel de 270 degres, graduations
 * exterieures, valeur en chiffres tabulaires au centre.
 *
 * L'arc s'anime de zero a sa valeur au montage, puis suit toute variation.
 * Sous prefers-reduced-motion il se pose directement a la bonne valeur.
 */
export function HudGauge({
  value,
  max = 100,
  label,
  unit,
  size = 96,
  tone = 'accent',
  caption,
  className,
}: HudGaugeProps) {
  const reduced = useReducedMotion();
  const color = TONE_VAR[tone];

  const safeMax = max > 0 ? max : 100;
  const ratio = Math.min(Math.max(value / safeMax, 0), 1);

  // Arc ouvert vers le bas : 270 degres utiles, depart a 135 degres.
  const stroke = Math.max(3, Math.round(size * 0.055));
  const radius = size / 2 - stroke * 1.6;
  const circumference = 2 * Math.PI * radius;
  const sweep = circumference * 0.75;
  const offset = sweep * (1 - ratio);

  return (
    <div
      className={cn('relative inline-flex flex-col items-center justify-center', className)}
      style={{ width: size, height: size }}
    >
      <div className="hud-ticks hud-ticks-spin absolute inset-0" aria-hidden="true" />

      <svg
        width={size}
        height={size}
        viewBox={`0 0 ${size} ${size}`}
        className="absolute inset-0 -rotate-[135deg]"
        aria-hidden="true"
      >
        <circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke="var(--color-border)"
          strokeWidth={stroke}
          strokeDasharray={`${sweep} ${circumference}`}
          strokeLinecap="butt"
        />
        <motion.circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          stroke={color}
          strokeWidth={stroke}
          strokeDasharray={`${sweep} ${circumference}`}
          strokeLinecap="butt"
          initial={reduced ? false : { strokeDashoffset: sweep }}
          animate={{ strokeDashoffset: offset }}
          transition={reduced ? { duration: 0 } : { duration: 1.1, ease: [0.16, 1, 0.3, 1] }}
          style={{ filter: `drop-shadow(0 0 6px ${color})` }}
        />
      </svg>

      <div className="relative z-[1] flex flex-col items-center leading-none">
        {label && (
          <span className="hud-label" style={{ fontSize: Math.max(8, size * 0.085) }}>
            {label}
          </span>
        )}
        <span
          className="hud-value"
          style={{ fontSize: Math.max(14, size * 0.26), color, marginTop: size * 0.04 }}
        >
          {Math.round(value)}
          {unit && (
            <span style={{ fontSize: '0.5em', marginLeft: '0.15em', opacity: 0.8 }}>{unit}</span>
          )}
        </span>
        {caption && (
          <span
            className="hud-mono mt-1 text-center"
            style={{ fontSize: Math.max(8, size * 0.08), color: 'var(--color-text-tertiary)' }}
          >
            {caption}
          </span>
        )}
      </div>
    </div>
  );
}
