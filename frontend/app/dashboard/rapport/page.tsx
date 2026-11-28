"use client";

// Rapport d'un mois : les indicateurs du tableau de bord calcules pour ce mois seulement, en tableaux.
// « Imprimer ou enregistrer en PDF » passe par le navigateur (aucune bibliotheque ajoutee). L'export CSV est
// enregistre au journal (qui, quoi, quelle periode).
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/AppShell";
import { round } from "@/components/Charts";
import { errorText } from "@/components/Codes";
import { Icon } from "@/components/Icon";
import { Status, StatusBadge } from "@/components/Status";
import { SiteFilter, SiteRef, initialSite, withSite } from "@/components/SiteFilter";
import { api, download } from "@/lib/api";

type Table = { title: string; columns: string[]; rows: string[][] };
type Section = {
  code: string;
  title: string;
  value: number | null;
  unit: string;
  value_label: string | null;
  status: Status;
  status_label: string;
  subtitle: string;
  source: string;
  scope: string;
  empty?: boolean;
  tables: Table[];
};
type Report = {
  month: string;
  label: string;
  from: string;
  to: string;
  complete: boolean;
  generated_at: string;
  generated_by: string;
  company: string;
  site: SiteRef | null;
  sites: SiteRef[];
  site_locked: boolean;
  sections: Section[];
};

const MONTHS = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"];
function lastMonths(n: number) {
  const d = new Date();
  return Array.from({ length: n }, (_, i) => {
    const m = new Date(d.getFullYear(), d.getMonth() - i, 1);
    return { code: `${m.getFullYear()}-${String(m.getMonth() + 1).padStart(2, "0")}`, label: `${MONTHS[m.getMonth()]} ${m.getFullYear()}` };
  });
}
const date = (iso: string) => new Date(iso).toLocaleDateString("fr-FR");

export default function RapportPage() {
  const { me } = useSession();
  const months = lastMonths(13);
  const [month, setMonth] = useState(months[0].code);
  const [site, setSite] = useState<string | null>(null);
  const [data, setData] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => setSite(initialSite()), []);

  const load = useCallback(() => {
    if (site === null) return;
    setData(null);
    api<Report>(withSite(`dashboard/report/?month=${month}`, site))
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, [month, site]);
  useEffect(() => {
    if (me) load();
  }, [me, load]);

  if (!me) return null;
  async function onExport() {
    try {
      await download("dashboard/export/", { kind: "report", month, site: data?.site?.id || null }, `tracalys-rapport-${month}.csv`);
      setMessage("Export CSV téléchargé. Il est enregistré au journal d'audit.");
    } catch (e) {
      setError(errorText(e));
    }
  }

  return (
    <main className="report">
      <div className="no-print" style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center", marginBottom: 12 }}>
        <Link href="/dashboard">Retour au tableau de bord</Link>
        <span style={{ flex: 1 }} />
        {data && <SiteFilter sites={data.sites} value={data.site?.id || ""} locked={data.site_locked} onChange={setSite} />}
        <label style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
          <span className="muted">Mois</span>
          <select value={month} onChange={(e) => setMonth(e.target.value)}>
            {months.map((m) => (
              <option key={m.code} value={m.code}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="primary" onClick={() => window.print()} disabled={!data}>
          <Icon name="printer" size={16} />
          Imprimer ou enregistrer en PDF
        </button>
        <button type="button" onClick={onExport} disabled={!data}>
          <Icon name="download" size={16} />
          Exporter en CSV
        </button>
      </div>
      {message && (
        <p className="notice no-print" role="status">
          {message}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {!data && !error && <p>Chargement...</p>}
      {data && (
        <>
          <header className="report-head">
            <h1>Rapport de {data.label}</h1>
            <p>
              <strong>{data.company}</strong>
              {data.site ? <> · site {data.site.name}</> : data.sites.length > 1 ? " · tous les sites" : ""} · du {date(data.from)} au {date(data.to)}
              {data.complete ? "" : " (mois en cours, chiffres à date)"}
            </p>
            <p className="muted">
              Édité le {new Date(data.generated_at).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" })} par {data.generated_by}, à partir des saisies dans Tracalys.
            </p>
          </header>
          <section className="report-summary">
            <table>
              <thead>
                <tr>
                  <th>Indicateur</th>
                  <th>Valeur</th>
                  <th>État</th>
                </tr>
              </thead>
              <tbody>
                {data.sections.map((s) => (
                  <tr key={s.code}>
                    <td>{s.title}</td>
                    <td>{s.empty ? "Aucune saisie" : s.value === null ? s.value_label || "Aucune donnée" : `${round(s.value)} ${s.unit}${s.value_label ? ` ${s.value_label}` : ""}`}</td>
                    <td>
                      <StatusBadge status={s.status} text={s.status_label} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </section>
          {data.sections.map((s) => (
            <section key={s.code} className="report-section">
              <h2>
                {s.title} <StatusBadge status={s.status} text={s.status_label} />
              </h2>
              {s.subtitle && <p>{s.subtitle}</p>}
              <p className="muted report-source">
                {s.scope === "now" ? "État au moment du rapport. " : ""}Source : {s.source}
              </p>
              {s.tables.filter((t) => t.rows.length).map((t, i) => (
                <div key={i} className="report-table">
                  <h3>{t.title}</h3>
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          {t.columns.map((c) => (
                            <th key={c}>{c}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {t.rows.map((r, j) => (
                          <tr key={j}>
                            {r.map((c, k) => (
                              <td key={k}>{c}</td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              ))}
              {s.empty && <p className="muted">Aucune saisie ce mois-ci.</p>}
            </section>
          ))}
        </>
      )}
    </main>
  );
}
