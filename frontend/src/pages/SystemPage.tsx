import { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import { Gauge, ShieldCheck, RefreshCw, CheckCircle2, AlertTriangle, XCircle } from 'lucide-react';
import { apiFetch } from '../lib/api';
import { HudPanel } from '../components/hud/HudPanel';

interface Budget {
  limits: { max_tokens_per_day: number | null; max_requests_per_hour: number | null };
  usage: { tokens_today: number; requests_this_hour: number };
}
interface Finding {
  status: string;
  name: string;
  message: string;
}

export function SystemPage() {
  const [budget, setBudget] = useState<Budget | null>(null);
  const [findings, setFindings] = useState<Finding[] | null>(null);
  const [scanning, setScanning] = useState(false);

  const [budgetError, setBudgetError] = useState<string | null>(null);

  // Sans controle de r.ok, une reponse 401 ("Missing Authorization header")
  // etait stockee telle quelle dans budget : budget.usage devenait undefined
  // et la page entiere tombait sur l'ecran d'erreur. On refuse tout ce qui
  // n'a pas la forme attendue.
  const loadBudget = async () => {
    try {
      const r = await apiFetch('/v1/budget');
      if (!r.ok) {
        setBudget(null);
        setBudgetError(
          r.status === 401 || r.status === 403
            ? 'Clé API absente ou refusée. Renseigne-la dans Réglages.'
            : `Le serveur a répondu ${r.status}.`,
        );
        return;
      }
      const data = (await r.json()) as Partial<Budget>;
      if (!data || typeof data !== 'object' || !data.usage || !data.limits) {
        setBudget(null);
        setBudgetError('Réponse inattendue du serveur.');
        return;
      }
      setBudget(data as Budget);
      setBudgetError(null);
    } catch {
      setBudget(null);
      setBudgetError('Serveur injoignable.');
    }
  };
  useEffect(() => {
    void loadBudget();
  }, []);

  const runScan = async () => {
    setScanning(true);
    setFindings(null);
    try {
      const r = await apiFetch('/v1/security/scan');
      if (!r.ok) {
        setFindings([]);
        return;
      }
      const data = await r.json();
      setFindings((data?.findings as Finding[]) || (Array.isArray(data) ? data : []));
    } catch {
      setFindings([]);
    } finally {
      setScanning(false);
    }
  };

  const iconFor = (status: string) => {
    const s = status.toLowerCase();
    if (s.includes('fail') || s.includes('error')) return <XCircle size={16} style={{ color: '#ef4444' }} />;
    if (s.includes('warn')) return <AlertTriangle size={16} style={{ color: '#f59e0b' }} />;
    return <CheckCircle2 size={16} style={{ color: '#22c55e' }} />;
  };

  return (
    <div style={{ padding: 32, maxWidth: 900, margin: '0 auto', color: 'var(--color-text)' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 12, marginBottom: 8 }}>
        <span className="hud-reticle" aria-hidden="true" />
        <h1 className="hud-title" style={{ fontSize: 22 }}>Système</h1>
      </div>
      <div className="hud-rail" style={{ marginBottom: 24 }} />

      <h2 style={h2Style} className="hud-label">
        <Gauge size={14} /> Budget
      </h2>
      <HudPanel bodyClassName="p-4">
        {budget ? (
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <div>Jetons aujourd'hui : <b className="hud-mono">{budget.usage.tokens_today}</b></div>
            <div>Limite par jour : <b className="hud-mono">{budget.limits.max_tokens_per_day ?? 'illimitée'}</b></div>
            <div>Requêtes cette heure : <b className="hud-mono">{budget.usage.requests_this_hour}</b></div>
            <div>Limite par heure : <b className="hud-mono">{budget.limits.max_requests_per_hour ?? 'illimitée'}</b></div>
          </div>
        ) : budgetError ? (
          <div className="hud-status" style={{ color: 'var(--color-warning)' }}>{budgetError}</div>
        ) : (
          <div className="hud-label">Lecture en cours<span className="hud-caret" /></div>
        )}
      </HudPanel>

      <h2 style={{ ...h2Style, marginTop: 28 }} className="hud-label">
        <ShieldCheck size={14} /> Confidentialité et sécurité
      </h2>
      <button
        onClick={() => void runScan()}
        disabled={scanning}
        style={btnStyle}
        className="hud-cut hud-cut-sm hud-block hud-label"
      >
        {scanning ? <RefreshCw size={14} className="animate-spin" /> : <ShieldCheck size={14} />}
        {scanning ? ' Scan en cours...' : ' Lancer un scan'}
      </button>
      {findings && (
        <HudPanel className="mt-3" bodyClassName="p-4">
          {findings.length === 0 ? (
            <div>Aucun problème détecté.</div>
          ) : (
            findings.map((f, i) => (
              <div key={i} style={{ display: 'flex', alignItems: 'flex-start', gap: 8, marginBottom: 8 }}>
                {iconFor(f.status)}
                <div>
                  <b>{f.name}</b>
                  <div style={{ color: 'var(--color-text-tertiary)', fontSize: 13 }}>{f.message}</div>
                </div>
              </div>
            ))
          )}
        </HudPanel>
      )}
    </div>
  );
}

const btnStyle: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 6,
  padding: '8px 14px',
  color: 'var(--color-text)',
  cursor: 'pointer',
};
const h2Style: CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 8,
  fontSize: 17,
  fontWeight: 600,
  marginBottom: 10,
};
