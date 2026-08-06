import { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Brain, Search, Plus, RefreshCw } from 'lucide-react';
import { apiFetch } from '../lib/api';

interface Stats {
  entries: number;
  backend: string;
  status: string;
}
interface MemResult {
  content?: string;
  text?: string;
  score?: number;
}

export function MemoryPage() {
  const [stats, setStats] = useState<Stats | null>(null);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState<MemResult[] | null>(null);
  const [searching, setSearching] = useState(false);
  const [newContent, setNewContent] = useState('');
  const [storing, setStoring] = useState(false);

  const loadStats = async () => {
    try {
      const r = await apiFetch('/v1/memory/stats');
      setStats((await r.json()) as Stats);
    } catch {
      setStats(null);
    }
  };
  useEffect(() => {
    void loadStats();
  }, []);

  const search = async () => {
    if (!query.trim()) return;
    setSearching(true);
    setResults(null);
    try {
      const r = await apiFetch('/v1/memory/search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, top_k: 5 }),
      });
      const data = await r.json();
      setResults((data.results as MemResult[]) || (Array.isArray(data) ? data : []));
    } catch {
      setResults([]);
    } finally {
      setSearching(false);
    }
  };

  const store = async () => {
    if (!newContent.trim()) return;
    setStoring(true);
    try {
      await apiFetch('/v1/memory/store', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: newContent }),
      });
      setNewContent('');
      await loadStats();
    } catch {
      /* ignore */
    } finally {
      setStoring(false);
    }
  };

  const notConfigured = stats?.status === 'not_configured' || stats?.backend === 'none';

  return (
    <div style={{ padding: 32, maxWidth: 900, margin: '0 auto', color: 'var(--color-text)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 8 }}>
        <Brain size={24} style={{ color: 'var(--color-accent)' }} />
        <h1 style={{ fontSize: 24, fontWeight: 600 }}>Mémoire</h1>
      </div>
      <p style={{ color: 'var(--color-text-secondary)', marginBottom: 20 }}>
        Mémoire long terme de Dan : {stats ? `${stats.entries} entrées (backend : ${stats.backend})` : '...'}
      </p>

      {notConfigured && (
        <div style={{ ...cardStyle, marginBottom: 16, borderColor: '#f59e0b' }}>
          Le backend mémoire n'est pas actif. Pour l'activer : dans le dossier OpenJarvis,
          lance <code>uv sync --extra memory-faiss</code> puis configure <code>[memory] default_backend</code>,
          et redémarre le serveur.
        </div>
      )}

      <h2 style={h2Style}>
        <Search size={18} /> Rechercher
      </h2>
      <div style={{ display: 'flex', gap: 8, marginBottom: 12 }}>
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && void search()}
          placeholder="Chercher dans la mémoire..."
          style={inputStyle}
        />
        <button onClick={() => void search()} disabled={searching} style={btnStyle}>
          {searching ? <RefreshCw size={14} className="animate-spin" /> : <Search size={14} />}
        </button>
      </div>
      {results && (
        <div style={cardStyle}>
          {results.length === 0 ? (
            <div>Aucun résultat.</div>
          ) : (
            results.map((r, i) => (
              <div key={i} style={{ marginBottom: 10, paddingBottom: 10, borderBottom: '1px solid var(--color-border)' }}>
                <div style={{ whiteSpace: 'pre-wrap' }}>{r.content || r.text || JSON.stringify(r)}</div>
                {typeof r.score === 'number' && (
                  <div style={{ color: 'var(--color-text-tertiary)', fontSize: 12 }}>score {r.score.toFixed(3)}</div>
                )}
              </div>
            ))
          )}
        </div>
      )}

      <h2 style={{ ...h2Style, marginTop: 28 }}>
        <Plus size={18} /> Ajouter une note
      </h2>
      <textarea
        value={newContent}
        onChange={(e) => setNewContent(e.target.value)}
        placeholder="Quelque chose dont Dan doit se souvenir..."
        style={{ ...inputStyle, minHeight: 80, resize: 'vertical' }}
      />
      <button onClick={() => void store()} disabled={storing} style={{ ...btnStyle, marginTop: 8 }}>
        {storing ? <RefreshCw size={14} className="animate-spin" /> : <Plus size={14} />} Mémoriser
      </button>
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
const inputStyle: CSSProperties = {
  flex: 1,
  width: '100%',
  padding: '8px 12px',
  borderRadius: 8,
  background: 'var(--color-bg-secondary)',
  color: 'var(--color-text)',
  border: '1px solid var(--color-border)',
  fontSize: 14,
};
const h2Style: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  fontSize: 17,
  fontWeight: 600,
  marginBottom: 10,
};
