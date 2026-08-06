import { useRef, useEffect, useState, useCallback } from 'react';
import { useNavigate } from 'react-router';
import { MessageBubble } from './MessageBubble';
import { InputArea } from './InputArea';
import { StreamingDots } from './StreamingDots';
import { useAppStore } from '../../lib/store';
import { PanelRightOpen, PanelRightClose, Database, MessageSquare, X } from 'lucide-react';
import { listConnectors } from '../../lib/connectors-api';
import { HudCore } from '../hud/HudCore';

function getGreeting(): string {
  const hour = new Date().getHours();
  if (hour < 12) return 'Bonjour Darius';
  if (hour < 18) return 'Bon apres-midi';
  return 'Bonsoir Darius';
}

export function ChatArea() {
  const messages = useAppStore((s) => s.messages);
  const streamState = useAppStore((s) => s.streamState);
  const voice = useAppStore((s) => s.voice);
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);
  const navigate = useNavigate();
  const listRef = useRef<HTMLDivElement>(null);
  const shouldAutoScroll = useRef(true);

  // Check if any data sources are connected
  const [hasConnectedSources, setHasConnectedSources] = useState<boolean | null>(null);
  const [bannerDismissed, setBannerDismissed] = useState(false);

  useEffect(() => {
    listConnectors()
      .then((list) => setHasConnectedSources(list.some((c) => c.connected)))
      .catch(() => setHasConnectedSources(null));
  }, []);

  useEffect(() => {
    if (shouldAutoScroll.current && listRef.current) {
      listRef.current.scrollTop = listRef.current.scrollHeight;
    }
  }, [messages, streamState.content]);

  const handleScroll = () => {
    if (!listRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = listRef.current;
    shouldAutoScroll.current = scrollHeight - scrollTop - clientHeight < 100;
  };

  const isEmpty = messages.length === 0 && !streamState.isStreaming;

  const PanelIcon = systemPanelOpen ? PanelRightClose : PanelRightOpen;

  // L'orbe est le visage de Dan : il ne disparait JAMAIS (2026-08-02). Avant,
  // il ne vivait que sur l'ecran vide ; le premier tour vocal ecrit dans le
  // chat le faisait disparaitre. Grand sur l'accueil, mini au-dessus du fil.
  const orbState =
    voice.speaking ? 'agent' : voice.thinking || streamState.isStreaming ? 'thinking' : 'idle';
  const orbLabel = voice.speaking
    ? 'Dan parle'
    : voice.thinking
      ? 'Dan reflechit'
      : voice.status === 'connected'
        ? 'Dan ecoute'
        : 'En ligne';
  const orbColor =
    voice.status === 'connected' ? 'var(--color-accent)' : 'var(--color-text-tertiary)';

  return (
    <div className="flex flex-col h-full">
      {/* Toggle bar */}
      <div className="flex items-center justify-end px-3 py-1.5 shrink-0">
        <button
          onClick={toggleSystemPanel}
          className="p-1.5 rounded-md transition-colors cursor-pointer"
          style={{ color: 'var(--color-text-tertiary)' }}
          title={`${systemPanelOpen ? 'Hide' : 'Show'} system panel (${navigator.platform.includes('Mac') ? '⌘' : 'Ctrl'}+I)`}
        >
          <PanelIcon size={16} />
        </button>
      </div>

      {/* Data sources banner */}
      {hasConnectedSources === false && !bannerDismissed && (
        <div
          className="mx-4 mb-2 flex items-center gap-3 px-4 py-3 rounded-lg text-sm shrink-0"
          style={{
            background: 'var(--color-accent-subtle)',
            border: '1px solid var(--color-border)',
          }}
        >
          <Database size={16} style={{ color: 'var(--color-accent)', flexShrink: 0 }} />
          <span style={{ color: 'var(--color-text-secondary)', flex: 1 }}>
            Connect your data sources (Gmail, iMessage, Slack, etc.) to get personalized answers.
          </span>
          <button
            onClick={() => navigate('/data-sources')}
            className="px-3 py-1 rounded text-xs font-medium cursor-pointer"
            style={{ background: 'var(--color-accent)', color: 'var(--color-on-accent)', border: 'none' }}
          >
            Connect
          </button>
          <button
            onClick={() => setBannerDismissed(true)}
            className="p-1 rounded cursor-pointer"
            style={{ color: 'var(--color-text-tertiary)', background: 'transparent', border: 'none' }}
          >
            <X size={14} />
          </button>
        </div>
      )}
      <div
        ref={listRef}
        onScroll={handleScroll}
        className="flex-1 overflow-y-auto"
      >
        {isEmpty ? (
          <div className="flex flex-col items-center justify-center h-full px-4">
            {/* L'orbe est le visage de la voix : il rayonne quand Dan parle,
                s'accelere quand un outil travaille, respire quand il ecoute.
                Le chat texte ne le pilote qu'en l'absence de session vocale. */}
            <HudCore state={orbState} size={232} />

            <h2
              className="hud-title text-2xl mt-8 mb-1.5"
              style={{ color: 'var(--color-text)' }}
            >
              {getGreeting()}
            </h2>
            <p
              className="hud-label mb-1"
              style={{ color: 'var(--color-text-secondary)', letterSpacing: '0.22em' }}
            >
              Systeme local
            </p>
            <p className="hud-status mb-8" style={{ color: orbColor }}>
              {orbLabel}
            </p>

            {/* Acces rapides */}
            <div className="flex gap-3">
              <button
                onClick={() => navigate('/data-sources')}
                className="hud-cut hud-cut-sm hud-block flex items-center gap-2 px-4 py-2.5 text-xs cursor-pointer"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <Database size={14} style={{ color: 'var(--color-accent)' }} />
                <span className="hud-label">Sources de donnees</span>
              </button>
              <button
                onClick={() => { navigate('/data-sources'); setTimeout(() => window.dispatchEvent(new CustomEvent('switch-tab', { detail: 'messaging' })), 100); }}
                className="hud-cut hud-cut-sm hud-block flex items-center gap-2 px-4 py-2.5 text-xs cursor-pointer"
                style={{ color: 'var(--color-text-secondary)' }}
              >
                <MessageSquare size={14} style={{ color: 'var(--color-accent)' }} />
                <span className="hud-label">Canaux de messagerie</span>
              </button>
            </div>
          </div>
        ) : (
          <div className="max-w-[var(--chat-max-width)] mx-auto px-4 py-6">
            {/* Mini-orbe permanent en tete du fil : le visage reste. */}
            <div className="flex flex-col items-center pb-4">
              <HudCore state={orbState} size={92} />
              <span className="hud-status mt-2" style={{ color: orbColor, fontSize: '0.6rem' }}>
                {orbLabel}
              </span>
            </div>
            {messages.map((msg, i) => {
              const isLastAssistant =
                i === messages.length - 1 && msg.role === 'assistant';
              return (
                <MessageBubble
                  key={msg.id}
                  message={msg}
                  isLive={isLastAssistant && streamState.isStreaming}
                />
              );
            })}
            {(() => {
              if (!streamState.isStreaming || streamState.content !== '') return null;
              // For research messages the ResearchTimeline handles its own
              // pre-content loading state - suppress the generic dots.
              const last = messages[messages.length - 1];
              if (last?.role === 'assistant' && last.isResearch) return null;
              return (
                <div className="flex justify-start mb-4">
                  <StreamingDots phase={streamState.phase} />
                </div>
              );
            })()}
          </div>
        )}
      </div>
      <InputArea />
    </div>
  );
}
