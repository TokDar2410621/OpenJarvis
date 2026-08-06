import type { ReactNode } from 'react';
import { cn } from '../../lib/utils';

interface HudPanelProps {
  children: ReactNode;
  /** Etiquette en haut a gauche, en capitales espacees. */
  title?: string;
  /** Zone libre en haut a droite : etat, compteur, action. */
  aside?: ReactNode;
  /** Chanfrein reduit, pour les blocs denses. */
  compact?: boolean;
  /** Equerres de visee aux angles. Coupe-les sur les listes longues. */
  brackets?: boolean;
  /** Balayage lent sur la surface. A reserver au bloc principal d'un ecran. */
  scan?: boolean;
  className?: string;
  bodyClassName?: string;
}

/**
 * Bloc d'instrumentation : angles chanfreines, filet cyan, en-tete a rail.
 *
 * Remplace .hud-panel (arrondi) partout ou l'ecran doit lire comme un
 * instrument plutot que comme une carte. Le chanfrein et le filet viennent
 * de .hud-cut dans hud.css, donc un seul endroit regle la geometrie.
 */
export function HudPanel({
  children,
  title,
  aside,
  compact = false,
  brackets = true,
  scan = false,
  className,
  bodyClassName,
}: HudPanelProps) {
  return (
    <section
      className={cn(
        'hud-cut hud-block',
        compact && 'hud-cut-sm',
        brackets && 'hud-frame',
        scan && 'hud-scan',
        className,
      )}
    >
      <div className={cn('p-4', bodyClassName)}>
        {(title || aside) && (
          <header className="mb-3">
            <div className="flex items-baseline justify-between gap-3">
              {title && <h3 className="hud-label">{title}</h3>}
              {aside && <div className="shrink-0">{aside}</div>}
            </div>
            <div className="hud-rail mt-2" />
          </header>
        )}
        {children}
      </div>
    </section>
  );
}
