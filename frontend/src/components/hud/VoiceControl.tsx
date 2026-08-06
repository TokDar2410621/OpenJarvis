import { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, MicOff, Loader2 } from 'lucide-react';
import { apiFetch } from '../../lib/api';
import { useAppStore } from '../../lib/store';

/** Prefixe des messages venus de la voix, pour les distinguer dans le chat. */
const VOICE_MARK = '🎙 ';

type VoiceState = 'disconnected' | 'connecting' | 'connected' | 'unknown' | 'unauthorized';

/**
 * Bouton voix du HUD : demarre et arrete le sidecar Gemini Live via
 * /v1/voice/*. Le micro et les enceintes sont ceux du PC serveur, pas du
 * navigateur : depuis le telephone, ce bouton allume la voix DE LA MACHINE.
 *
 * Etats : eteint (gris), connecting (jaune, session en cours d'etablissement),
 * connected (cyan pulsant, Dan ecoute).
 */
export function VoiceControl() {
  const [state, setState] = useState<VoiceState>('unknown');
  const [busy, setBusy] = useState(false);

  const setVoice = useAppStore((s) => s.setVoice);
  // Pont transcriptions (2026-08-01) : les tours vocaux entrent dans le chat.
  // Demarre 10 min dans le passe (2026-08-02) : au chargement, la page rejoue
  // la conversation recente au lieu de n'afficher que ce qui vient APRES elle.
  // Sans ca, "pourquoi je ne vois rien ?" etait la reponse garantie de tout
  // rechargement. Les ids de messages etant derives du timestamp du tour, un
  // rejeu ne duplique pas ce qui est deja dans la conversation active.
  const lastTurnT = useRef(Date.now() / 1000 - 600);

  const pullTranscripts = useCallback(async () => {
    try {
      const r = await apiFetch(`/v1/voice/transcript?after=${lastTurnT.current}`);
      if (!r.ok) return;
      const data = await r.json();
      const turns: Array<{ t: number; user: string; dan: string }> = data?.turns ?? [];
      if (!turns.length) return;

      const s = useAppStore.getState();
      let convId = s.activeId;
      if (!convId) {
        convId = s.createConversation(s.selectedModel || undefined);
      }
      // Dedup par id : le rejeu au chargement ne doit pas dupliquer les tours
      // deja presents dans la conversation.
      const seen = new Set(useAppStore.getState().messages.map((m) => m.id));
      for (const turn of turns) {
        lastTurnT.current = Math.max(lastTurnT.current, turn.t);
        if (turn.user && !seen.has(`voice-u-${turn.t}`)) {
          s.addMessage(convId, {
            id: `voice-u-${turn.t}`,
            role: 'user',
            content: VOICE_MARK + turn.user,
            timestamp: Math.round(turn.t * 1000),
          });
        }
        if (turn.dan && !seen.has(`voice-a-${turn.t}`)) {
          s.addMessage(convId, {
            id: `voice-a-${turn.t}`,
            role: 'assistant',
            content: VOICE_MARK + turn.dan,
            timestamp: Math.round(turn.t * 1000),
          });
        }
      }
    } catch {
      // cosmetique, le poll suivant rattrapera
    }
  }, []);

  const refresh = useCallback(async () => {
    try {
      const r = await apiFetch('/v1/voice/status');
      // 401 = cle API absente des Reglages : c'est LA cause silencieuse
      // classique (vecu le 2026-07-29), on l'affiche au lieu de l'avaler.
      if (r.status === 401 || r.status === 403) return setState('unauthorized');
      if (!r.ok) return setState('unknown');
      const data = await r.json();
      const status = (data?.status as VoiceState) ?? 'unknown';
      setState(status);
      // Nourrit l'orbe : il vit au rythme de la voix.
      setVoice({
        status,
        speaking: Boolean(data?.detail?.speaking),
        thinking: Boolean(data?.detail?.thinking),
      });
      // Et ramene la conversation vocale dans le chat.
      if (status === 'connected') void pullTranscripts();
    } catch {
      setState('unknown');
    }
  }, [setVoice, pullTranscripts]);

  useEffect(() => {
    void refresh();
    // 2,5 s quand la voix est active (l'orbe suit parle/reflechit), 5 s en
    // etablissement de session, 15 s eteinte.
    const period = state === 'connected' ? 2500 : state === 'connecting' ? 5000 : 15000;
    const interval = setInterval(refresh, period);
    return () => clearInterval(interval);
  }, [refresh, state]);

  const toggle = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const target = state === 'disconnected' || state === 'unknown' ? 'start' : 'stop';
      const r = await apiFetch(`/v1/voice/${target}`, { method: 'POST' });
      if (r.ok) {
        const data = await r.json();
        setState((data?.status as VoiceState) ?? 'unknown');
      }
    } catch {
      // le poll suivant remettra l'etat d'aplomb
    } finally {
      setBusy(false);
    }
  };

  const on = state === 'connected';
  const connecting = state === 'connecting';
  const noAuth = state === 'unauthorized';
  const color = on
    ? 'var(--color-accent)'
    : connecting
      ? 'var(--color-warning)'
      : noAuth
        ? 'var(--color-error)'
        : 'var(--color-text-tertiary)';

  return (
    <button
      onClick={() => void toggle()}
      disabled={busy}
      className="hud-cut hud-cut-sm hud-block flex items-center gap-2 px-3 py-1.5 cursor-pointer"
      style={{ color }}
      title={
        noAuth
          ? 'Cle API manquante ou refusee : renseigne-la dans Reglages, puis reviens.'
          : on
            ? 'Voix active : Dan ecoute au micro du PC. Cliquer pour couper.'
            : connecting
              ? 'Session voix en cours d’etablissement...'
              : 'Demarrer la voix (micro du PC serveur)'
      }
    >
      {busy || connecting ? (
        <Loader2 size={14} className="animate-spin" />
      ) : on ? (
        <Mic size={14} />
      ) : (
        <MicOff size={14} />
      )}
      <span className="hud-label" style={{ color, fontSize: '0.625rem' }}>
        {noAuth ? 'Cle API ?' : on ? 'Voix ON' : connecting ? 'Voix...' : 'Voix'}
      </span>
      {on && <span className="hud-heartbeat" aria-hidden="true" />}
    </button>
  );
}
