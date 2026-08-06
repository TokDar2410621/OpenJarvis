import { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Network, RefreshCw, CheckCircle2, XCircle, Plug } from 'lucide-react';
import { apiFetch } from '../lib/api';

interface MCPServer {
  name: string;
  transport: string;
  target: string;
}

interface CheckResult {
  connected: boolean;
  tools: number;
  tool_names?: string[];
  error?: string;
}

export function MCPPage() {
  const [enabled, setEnabled] = useState(false);
  const [servers, setServers] = useState<MCPServer[]>([]);
  const [loading, setLoading] = useState(true);
  const [checking, setChecking] = useState(false);
  const [check, setCheck] = useState<CheckResult | null>(null);

  const load = async () => {
    setLoading(true);
    try {
      const res = await apiFetch('/v1/mcp/servers');
      const data = await res.json();
      setEnabled(Boolean(data.enabled));
      setServers((data.servers as MCPServer[]) || []);
    } catch {
      setServers([]);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const runCheck = async () => {
    setChecking(true);
    setCheck(null);
    try {
      const res = await apiFetch('/v1/mcp/servers/check', { method: 'POST' });
      setCheck((await res.json()) as CheckResult);
    } catch (e) {
      setCheck({ connected: false, tools: 0, error: String(e) });
    } finally {
      setChecking(false);
    }
  };

  return (
    <div style={{ padding: 32, maxWidth: 900, margin: '0 auto', color: 'var(--color-text)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 8 }}>
        <Network size={24} style={{ color: 'var(--color-accent)' }} />
        <h1 style={{ fontSize: 24, fontWeight: 600 }}>Connexions MCP</h1>
      </div>
      <p style={{ color: 'var(--color-text-secondary)', marginBottom: 24 }}>
        Serveurs MCP externes branchés sur Dan (ton Cerveau Obsidian, et les futurs : GitHub, Stripe, etc.).
      </p>

      <div style={{ display: 'flex', gap: 12, marginBottom: 24 }}>
        <button onClick={() => void load()} disabled={loading} style={btnStyle}>
          <RefreshCw size={14} /> Rafraîchir
        </button>
        <button onClick={() => void runCheck()} disabled={checking} style={btnStyle}>
          {checking ? <RefreshCw size={14} className="animate-spin" /> : <Plug size={14} />}
          {checking ? ' Test en cours...' : ' Tester la connexion'}
        </button>
      </div>

      {!enabled && (
        <div style={cardStyle}>MCP désactivé dans la configuration (tools.mcp.enabled = false).</div>
      )}

      {loading ? (
        <div style={cardStyle}>Chargement...</div>
      ) : servers.length === 0 ? (
        <div style={cardStyle}>Aucun serveur MCP configuré.</div>
      ) : (
        servers.map((s) => (
          <div key={s.name} style={cardStyle}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <Network size={18} style={{ color: 'var(--color-accent)' }} />
              <span style={{ fontWeight: 600, fontSize: 16 }}>{s.name}</span>
              <span style={badgeStyle}>{s.transport}</span>
            </div>
            <div
              style={{
                marginTop: 8,
                color: 'var(--color-text-tertiary)',
                fontSize: 13,
                wordBreak: 'break-all',
              }}
            >
              {s.target}
            </div>
          </div>
        ))
      )}

      {check && (
        <div style={{ ...cardStyle, marginTop: 16 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            {check.connected ? (
              <CheckCircle2 size={18} style={{ color: 'var(--color-success, #22c55e)' }} />
            ) : (
              <XCircle size={18} style={{ color: 'var(--color-error, #ef4444)' }} />
            )}
            <span style={{ fontWeight: 600 }}>
              {check.connected
                ? `Connecté : ${check.tools} outils disponibles`
                : 'Non connecté'}
            </span>
          </div>
          {check.error && (
            <div style={{ marginTop: 8, color: 'var(--color-error, #ef4444)', fontSize: 13 }}>
              {check.error}
            </div>
          )}
          {check.tool_names && check.tool_names.length > 0 && (
            <div style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', gap: 6 }}>
              {check.tool_names.map((n) => (
                <span key={n} style={badgeStyle}>
                  {n}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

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
const cardStyle: CSSProperties = {
  padding: 16,
  borderRadius: 10,
  background: 'var(--color-bg-secondary)',
  border: '1px solid var(--color-border)',
  marginBottom: 12,
};
const badgeStyle: CSSProperties = {
  padding: '2px 8px',
  borderRadius: 6,
  background: 'var(--color-bg-tertiary)',
  color: 'var(--color-text-secondary)',
  fontSize: 12,
};
