import { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Newspaper, RefreshCw, Sparkles } from 'lucide-react';
import { apiFetch, getBase } from '../lib/api';

interface Digest {
  text?: string;
  generated_at?: string;
  model_used?: string;
  voice_used?: string;
  audio_available?: boolean;
  sections?: Array<{ title?: string; content?: string }>;
}

export function DigestPage() {
  const [digest, setDigest] = useState<Digest | null>(null);
  const [status, setStatus] = useState<'loading' | 'none' | 'ok'>('loading');
  const [generating, setGenerating] = useState(false);

  const load = async () => {
    setStatus('loading');
    try {
      const r = await apiFetch('/api/digest');
      if (!r.ok) {
        setStatus('none');
        return;
      }
      setDigest((await r.json()) as Digest);
      setStatus('ok');
    } catch {
      setStatus('none');
    }
  };
  useEffect(() => {
    void load();
  }, []);

  const generate = async () => {
    setGenerating(true);
    try {
      await apiFetch('/api/digest/generate', { method: 'POST' });
      await load();
    } catch {
      /* ignore */
    } finally {
      setGenerating(false);
    }
  };

  return (
    <div style={{ padding: 32, maxWidth: 900, margin: '0 auto', color: 'var(--color-text)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 8 }}>
        <Newspaper size={24} style={{ color: 'var(--color-accent)' }} />
        <h1 style={{ fontSize: 24, fontWeight: 600 }}>Briefing</h1>
      </div>
      <p style={{ color: 'var(--color-text-secondary)', marginBottom: 20 }}>
        Le briefing quotidien de Dan (agenda, mails, actu). La génération peut prendre un moment.
      </p>

      <button onClick={() => void generate()} disabled={generating} style={btnStyle}>
        {generating ? <RefreshCw size={14} className="animate-spin" /> : <Sparkles size={14} />}
        {generating ? ' Génération en cours...' : ' Générer maintenant'}
      </button>

      <div style={{ ...cardStyle, marginTop: 16 }}>
        {status === 'loading' && <div>Chargement...</div>}
        {status === 'none' && <div>Aucun briefing pour le moment. Clique sur "Générer maintenant".</div>}
        {status === 'ok' && digest && (
          <div>
            {digest.generated_at && (
              <div style={{ color: 'var(--color-text-tertiary)', fontSize: 12, marginBottom: 10 }}>
                Généré le {digest.generated_at}
                {digest.model_used ? ` - ${digest.model_used}` : ''}
              </div>
            )}
            {digest.audio_available && (
              <audio controls src={`${getBase()}/api/digest/audio`} style={{ width: '100%', marginBottom: 12 }} />
            )}
            {digest.text && (
              <div style={{ whiteSpace: 'pre-wrap', lineHeight: 1.6 }}>{digest.text}</div>
            )}
            {digest.sections?.map((s, i) => (
              <div key={i} style={{ marginTop: 12 }}>
                {s.title && <b>{s.title}</b>}
                {s.content && <div style={{ whiteSpace: 'pre-wrap' }}>{s.content}</div>}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

const cardStyle: CSSProperties = {
  padding: 16,
  borderRadius: 10,
  background: 'var(--color-bg-secondary)',
  border: '1px solid var(--color-border)',
};
const btnStyle: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 6,
  padding: '8px 14px',
  borderRadius: 8,
  background: 'var(--color-bg-secondary)',
  color: 'var(--color-text)',
  border: '1px solid var(--color-border)',
  cursor: 'pointer',
  fontSize: 14,
};
