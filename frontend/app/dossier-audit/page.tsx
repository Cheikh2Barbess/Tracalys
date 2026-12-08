"use client";

// Dossier de preuves d'audit (certification bio) : les enregistrements de Tracalys rassembles pour l'auditeur, a
// imprimer en PDF depuis le navigateur (aucune bibliotheque ajoutee). Ce n'est pas un rapport d'audit : aucune
// conclusion ni notation. Chaque generation est enregistree au journal d'audit.
import Link from "next/link";
import { useEffect, useState } from "react";
import { useSession } from "@/components/AppShell";
import { BoxGroup, BoxPlot, SankeyChart, SankeyDetail } from "@/components/BusinessCharts";
import { Bars, LineChart, Series } from "@/components/Charts";
import { errorText } from "@/components/Codes";
import { Icon } from "@/components/Icon";
import { SiteFilter, SiteRef, initialSite } from "@/components/SiteFilter";
import { api } from "@/lib/api";

type Table = { title: string; columns: string[]; rows: string[][]; note: string };
type Chart =
  | { kind: "line"; title: string; unit: string; series: Series[]; aggregate?: string }
  | { kind: "bars"; title: string; unit: string; bars: { label: string; value: number }[] }
  | { kind: "boxplot"; title: string; unit: string; groups: BoxGroup[]; shared_scale: boolean }
  | SankeyDetail;
type Section = {
  code: string;
  title: string;
  purpose: string;
  source: string;
  facts: { label: string; value: string }[];
  charts: Chart[];
  tables: Table[];
  missing?: string[];
  empty?: string;
  chosen?: string;
  timing_note?: string;
};
type Dossier = {
  title: string;
  standard: string;
  not_a_report: string;
  company: string;
  site: SiteRef | null;
  product: { id: string; name: string } | null;
  from: string;
  to: string;
  with_producers: boolean;
  generated_at: string;
  generated_by: string;
  sections: Section[];
  missing: string[];
};
type Options = { products: { id: string; name: string }[]; sites: SiteRef[]; site_locked: boolean; max_days: number };

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const fr = (s: string) => s.split("-").reverse().join("/");

function SectionView({ s, index }: { s: Section; index: number }) {
  return (
    <section className="report-section dossier-section">
      <h2>
        {index}. {s.title}
      </h2>
      <p>{s.purpose}</p>
      <p className="muted report-source">Source : {s.source}</p>
      {s.chosen && <p className="muted">{s.chosen}</p>}
      {s.empty ? (
        <p className="notice">{s.empty}</p>
      ) : (
        <>
          <dl className="dossier-facts">
            {s.facts.map((f) => (
              <div key={f.label}>
                <dt>{f.label}</dt>
                <dd>{f.value}</dd>
              </div>
            ))}
          </dl>
          {s.timing_note && <p className="muted">{s.timing_note}</p>}
          {s.charts.map((c) => (
            <figure key={c.title} className="dossier-chart">
              <figcaption>{c.title}</figcaption>
              {c.kind === "line" && <LineChart series={c.series} unit={c.unit} aggregate={c.aggregate || "sum"} />}
              {c.kind === "bars" && <Bars bars={c.bars} unit={c.unit} />}
              {c.kind === "boxplot" && <BoxPlot groups={c.groups} unit={c.unit} sharedScale={c.shared_scale} />}
              {c.kind === "sankey" && <SankeyChart detail={c} />}
            </figure>
          ))}
          {s.tables.map((t) => (
            <div key={t.title} className="report-table">
              <h3>{t.title}</h3>
              {t.rows.length === 0 ? (
                <p className="muted">Aucune ligne sur la période.</p>
              ) : (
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
              )}
              {t.note && <p className="muted">{t.note}</p>}
            </div>
          ))}
        </>
      )}
      {s.missing && s.missing.length > 0 && (
        <div className="dossier-missing">
          <strong>Non géré par Tracalys, à fournir à part :</strong>
          <ul>
            {s.missing.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}

export default function DossierAuditPage() {
  const { me } = useSession();
  const today = new Date();
  const [from, setFrom] = useState(iso(new Date(today.getFullYear(), 0, 1)));
  const [to, setTo] = useState(iso(today));
  const [site, setSite] = useState<string | null>(null);
  const [product, setProduct] = useState("");
  const [lotCode, setLotCode] = useState("");
  const [producers, setProducers] = useState(false);
  const [options, setOptions] = useState<Options | null>(null);
  const [data, setData] = useState<Dossier | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => setSite(initialSite()), []);
  useEffect(() => {
    if (!me) return;
    api<Options>("dashboard/audit-dossier/options/")
      .then(setOptions)
      .catch((e) => setError(errorText(e)));
  }, [me]);

  if (!me) return null;

  async function generate() {
    setBusy(true);
    setError(null);
    try {
      const body = { date_from: from, date_to: to, site: site || null, product: product || null, lot_code: lotCode, producers };
      setData(await api<Dossier>("dashboard/audit-dossier/", { method: "POST", body: JSON.stringify(body) }));
    } catch (e) {
      setData(null);
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="report dossier">
      <div className="no-print">
        <h1>Dossier de preuves d&apos;audit</h1>
        <p className="muted">
          Rassemble les enregistrements demandés le jour d&apos;une inspection bio : bilan matière, test de traçabilité, parcelles, séparation, contrôles et
          non-conformités. Ce n&apos;est pas un rapport d&apos;audit : les constats et la conclusion appartiennent à l&apos;organisme certificateur.
        </p>
        <div className="form-grid dossier-form">
          <label>
            Du
            <input type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} />
          </label>
          <label>
            Au
            <input type="date" value={to} max={iso(today)} onChange={(e) => setTo(e.target.value)} />
          </label>
          <label>
            Produit
            <select value={product} onChange={(e) => setProduct(e.target.value)}>
              <option value="">Tous les produits</option>
              {options?.products.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          {options && <SiteFilter sites={options.sites} value={site || ""} locked={options.site_locked} onChange={setSite} />}
          <label>
            Lot du test de traçabilité (facultatif)
            <input value={lotCode} onChange={(e) => setLotCode(e.target.value)} placeholder="Par défaut : dernier lot bio expédié" />
          </label>
          <label className="check">
            <input type="checkbox" checked={producers} onChange={(e) => setProducers(e.target.checked)} /> Afficher le nom des producteurs
          </label>
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 8, margin: "12px 0" }}>
          <button type="button" className="primary" onClick={generate} disabled={busy}>
            <Icon name="file-check" size={16} />
            {busy ? "Préparation..." : "Préparer le dossier"}
          </button>
          <button type="button" onClick={() => window.print()} disabled={!data}>
            <Icon name="printer" size={16} />
            Imprimer ou enregistrer en PDF
          </button>
          <Link href="/rappel" className="btn-link">
            Écran Rappel
          </Link>
        </div>
        {data && <p className="notice" role="status">Dossier prêt. Sa préparation est enregistrée au journal d&apos;audit.</p>}
        {error && <p role="alert">{error}</p>}
      </div>
      {data && (
        <>
          <header className="report-head dossier-cover">
            <p className="muted">{data.standard}</p>
            <h1>{data.title}</h1>
            <p>
              <strong>{data.company}</strong>
              {data.site ? ` · site ${data.site.name}` : " · tous les sites"}
              {data.product ? ` · produit ${data.product.name}` : " · tous les produits"}
            </p>
            <p>
              Période du {fr(data.from)} au {fr(data.to)}
            </p>
            <p className="muted">
              Préparé le {new Date(data.generated_at).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" })} par {data.generated_by}, à partir
              des saisies dans Tracalys.
              {data.with_producers ? " Noms des producteurs affichés." : " Noms des producteurs remplacés par un numéro."}
            </p>
            <p className="dossier-warning">{data.not_a_report}</p>
            <h2>Sommaire</h2>
            <ol>
              {data.sections.map((s) => (
                <li key={s.code}>{s.title}</li>
              ))}
            </ol>
            <h2>À fournir à part (non géré par Tracalys)</h2>
            <ul>
              {data.missing.map((m) => (
                <li key={m}>{m}</li>
              ))}
            </ul>
          </header>
          {data.sections.map((s, i) => (
            <SectionView key={s.code} s={s} index={i + 1} />
          ))}
        </>
      )}
    </main>
  );
}
