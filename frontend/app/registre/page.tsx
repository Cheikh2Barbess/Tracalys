"use client";

// Registre de production : le registre papier du pilote (une ligne par lot fini), rempli par Tracalys a partir des
// declarations. Le volume traite vient de la genealogie (matiere de depart entree dans le lot fini), l'ecart est
// calcule. Colis et sachets : saisis a la declaration de conditionnement. Impression et export CSV.
import { FormEvent, useCallback, useEffect, useState } from "react";
import { OrganicBadge, day, errorText, fmt, withUnit } from "@/components/Codes";
import { Waterfall } from "@/components/Charts";
import { api, download } from "@/lib/api";

type Origin = { lot_id: string; code: string; supplier_lot_code: string; supplier: string | null; variety: string | null; date: string; quantity: string };
type Row = {
  run_id: string;
  date: string;
  step_label: string;
  site_name: string | null;
  article_code: string;
  article_name: string;
  unit: string;
  organic_status: string;
  caliber: string | null;
  origins: Origin[];
  treated_quantity: string;
  output_quantity: string;
  gap_quantity: string | null;
  yield_pct: string | null;
  lot_code: string;
  package_count: number | null;
  bag_count: number | null;
  bag_avg: string | null;
};
type Totals = { rows: number; treated_quantity: string; output_quantity: string; gap_quantity: string | null; yield_pct: string | null; package_count: number; bag_count: number };
type Register = { rows: Row[]; totals: Totals; sites: { id: string; name: string }[] };

export default function Registre() {
  const [data, setData] = useState<Register | null>(null);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = useCallback(() => {
    const params = new URLSearchParams(filters);
    api<Register>(`production/register/${params.toString() ? `?${params}` : ""}`)
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, [filters]);
  useEffect(load, [load]);

  function onFilter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const next: Record<string, string> = {};
    for (const key of ["date_from", "date_to", "site"]) {
      const v = String(form.get(key) || "");
      if (v) next[key] = v;
    }
    setFilters(next);
  }

  async function onExport() {
    setMessage(null);
    try {
      await download("production/register/export/", filters, "tracalys-registre-production.csv");
      setMessage("Export CSV téléchargé. Il est enregistré au journal d'audit.");
    } catch (e) {
      setError(errorText(e));
    }
  }

  const t = data?.totals;
  return (
    <main>
      <h1>Registre de production</h1>
      <p>
        Une ligne par lot fini, comme le registre papier : lot matière d&apos;origine, volume traité, volume fini, écart, colis et
        sachets. Rien n&apos;est ressaisi : tout vient des déclarations de production.
      </p>
      {error && <p role="alert">{error}</p>}
      {message && <p className="notice" role="status">{message}</p>}
      <form onSubmit={onFilter} className="no-print" style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
        <label>
          Du <input type="date" name="date_from" />
        </label>
        <label>
          au <input type="date" name="date_to" />
        </label>
        {data && data.sites.length > 1 && (
          <select name="site" defaultValue="">
            <option value="">Tous les sites</option>
            {data.sites.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name}
              </option>
            ))}
          </select>
        )}
        <button type="submit">Afficher</button>
        <button type="button" onClick={() => window.print()}>
          Imprimer
        </button>
        <button type="button" onClick={onExport}>
          Exporter en CSV
        </button>
      </form>
      {data && t && (
        <>
          <h2>De la matière au produit fini (kg)</h2>
          <Waterfall
            unit="kg"
            steps={[
              { code: "traite", label: "Volume traité", value: Number(t.treated_quantity), total: true, estimate: false, note: "Matière de départ entrée dans les lots finis" },
              { code: "ecart", label: "Écart (eau évaporée, déchets)", value: t.gap_quantity === null ? null : -Number(t.gap_quantity), total: false, estimate: false, note: "Calculé : traité moins fini" },
              { code: "fini", label: "Volume fini", value: Number(t.output_quantity), total: true, estimate: false, note: "Somme des lots finis" },
            ]}
          />
          <p>
            {t.rows} lot{t.rows > 1 ? "s" : ""} fini{t.rows > 1 ? "s" : ""}
            {t.yield_pct !== null && <> · rendement global {fmt(t.yield_pct)} %</>} · {t.package_count} colis · {t.bag_count} sachets
          </p>
          {data.rows.length === 0 ? (
            <p>Aucun lot fini sur la période.</p>
          ) : (
            <table cellPadding={4} style={{ width: "100%" }}>
              <thead>
                <tr style={{ textAlign: "left" }}>
                  <th>Date de préparation</th>
                  <th>N° lot MP</th>
                  <th>Produit</th>
                  <th className="num">Volume traité</th>
                  <th className="num">Volume produit fini</th>
                  <th className="num">Écart</th>
                  <th className="num">Rendement</th>
                  <th>N° lot produit fini</th>
                  <th className="num">Colis</th>
                  <th className="num">Sachets</th>
                  <th className="num">Poids moyen d&apos;un sachet</th>
                </tr>
              </thead>
              <tbody>
                {data.rows.map((r) => (
                  <tr key={r.run_id} style={{ verticalAlign: "top" }}>
                    <td>{day(r.date)}</td>
                    <td>
                      {r.origins.map((o) => (
                        <div key={o.lot_id}>
                          {o.code}
                          {o.supplier_lot_code && <small> ({o.supplier_lot_code})</small>}
                          {r.origins.length > 1 && <small> · {withUnit(o.quantity, r.unit)}</small>}
                        </div>
                      ))}
                      {r.origins.length > 1 && <small style={{ color: "#8a5a00" }}>Plusieurs lots de réception</small>}
                    </td>
                    <td>
                      {r.article_name} <OrganicBadge status={r.organic_status} />
                      {r.caliber && <small> · calibre {r.caliber}</small>}
                      {r.site_name && (
                        <>
                          <br />
                          <small>{r.site_name}</small>
                        </>
                      )}
                    </td>
                    <td className="num">{withUnit(r.treated_quantity, r.unit)}</td>
                    <td className="num">{withUnit(r.output_quantity, r.unit)}</td>
                    <td className="num">{r.gap_quantity === null ? "" : withUnit(r.gap_quantity, r.unit)}</td>
                    <td className="num">{r.yield_pct === null ? "" : `${fmt(r.yield_pct)} %`}</td>
                    <td>
                      <strong>{r.lot_code}</strong>
                    </td>
                    <td className="num">{r.package_count ?? ""}</td>
                    <td className="num">{r.bag_count ?? ""}</td>
                    <td className="num">{r.bag_avg === null ? "" : withUnit(r.bag_avg, r.unit)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      )}
    </main>
  );
}
