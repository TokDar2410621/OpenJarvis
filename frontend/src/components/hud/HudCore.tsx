import { motion, useReducedMotion } from 'motion/react';
import { cn } from '../../lib/utils';

export type CoreState = 'idle' | 'thinking' | 'agent';

interface HudCoreProps {
  state?: CoreState;
  size?: number;
  /** Libelle sous le noyau. Coupe-le quand le contexte le dit deja. */
  caption?: string;
  className?: string;
}

const STATE_TONE: Record<CoreState, string> = {
  idle: 'var(--color-accent)',
  thinking: 'var(--color-accent)',
  agent: 'var(--color-accent-purple)',
};

/**
 * Le noyau : anneaux concentriques, arcs contrarotatifs, coeur lumineux.
 *
 * C'est le seul element purement figuratif du HUD, et il porte une
 * information reelle : au repos il respire lentement, il accelere pendant
 * une inference, il vire au violet quand un agent travaille. Sous
 * prefers-reduced-motion tout s'immobilise sans rien perdre en lisibilite.
 */
export function HudCore({ state = 'idle', size = 240, caption, className }: HudCoreProps) {
  const reduced = useReducedMotion();
  const tone = STATE_TONE[state];
  const fast = state !== 'idle';

  const spin = (duration: number, direction: 1 | -1) =>
    reduced
      ? {}
      : {
          animate: { rotate: 360 * direction },
          transition: { duration, ease: 'linear' as const, repeat: Infinity },
        };

  return (
    <div className={cn('relative inline-flex flex-col items-center', className)}>
      <div className="relative" style={{ width: size, height: size }}>
        {/* Anneau exterieur : graduations fines, rotation lente */}
        <motion.div
          className="absolute inset-0 rounded-full"
          style={{
            background: `repeating-conic-gradient(from 0deg, ${tone} 0deg 0.6deg, transparent 0.6deg 5deg)`,
            mask: 'radial-gradient(circle, transparent 0 calc(50% - 8px), #000 calc(50% - 8px) calc(50% - 1px), transparent calc(50% - 1px))',
            WebkitMask:
              'radial-gradient(circle, transparent 0 calc(50% - 8px), #000 calc(50% - 8px) calc(50% - 1px), transparent calc(50% - 1px))',
            opacity: 0.4,
          }}
          {...spin(fast ? 26 : 72, 1)}
        />

        {/* Arc principal : segment ouvert, sens inverse */}
        <motion.div
          className="absolute rounded-full"
          style={{
            inset: size * 0.11,
            border: `1px solid ${tone}`,
            borderRightColor: 'transparent',
            borderBottomColor: 'transparent',
            opacity: 0.85,
            filter: `drop-shadow(0 0 8px ${tone})`,
          }}
          {...spin(fast ? 3.4 : 11, -1)}
        />

        {/* Arc secondaire, plus court */}
        <motion.div
          className="absolute rounded-full"
          style={{
            inset: size * 0.2,
            border: `1px dashed ${tone}`,
            borderTopColor: 'transparent',
            borderLeftColor: 'transparent',
            opacity: 0.45,
          }}
          {...spin(fast ? 6 : 19, 1)}
        />

        {/* Couronne pleine, statique : donne l'assise */}
        <div
          className="absolute rounded-full"
          style={{
            inset: size * 0.3,
            border: `1px solid color-mix(in srgb, ${tone} 35%, transparent)`,
          }}
        />

        {/* Coeur */}
        <motion.div
          className="absolute rounded-full"
          style={{
            inset: size * 0.37,
            background: `radial-gradient(circle at 38% 32%, color-mix(in srgb, ${tone} 85%, white), ${tone} 45%, color-mix(in srgb, ${tone} 22%, transparent) 78%)`,
            boxShadow: `0 0 ${size * 0.22}px color-mix(in srgb, ${tone} 45%, transparent)`,
          }}
          animate={reduced ? {} : { scale: fast ? [1, 1.06, 1] : [1, 1.03, 1], opacity: [0.85, 1, 0.85] }}
          transition={
            reduced ? { duration: 0 } : { duration: fast ? 1.4 : 3.6, repeat: Infinity, ease: 'easeInOut' }
          }
        />
      </div>

      {caption && (
        <span className="hud-label mt-4" style={{ color: 'var(--color-text-secondary)' }}>
          {caption}
        </span>
      )}
    </div>
  );
}
