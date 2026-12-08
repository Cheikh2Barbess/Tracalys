"use client";

// Tri a la reception (rappel du pilote, 08/12/2026) : les fruits recus sont tries. Pourris et abimes sont ecartes,
// chacun avec sa quantite. Les murs deviennent un lot qui part au lavage, les pas murs un lot qui part au
// murissement. Les deux lots restent les enfants du lot recu : tracabilite et rendement par lot de reception.
import { FormEvent, useCallback, useEffect, useState } from "react";
import { LateEntry, LateFlag, Option, OrganicBadge, errorText, lateFields, when, withUnit } from "@/components/Codes";
import { Person } from "@/components/Person";
import { api } from "@/lib/api";

type Lot = { id: string; code: string; article_name: string; base_unit: string; balance: string; organic_status: string; supplier_lot_code?: string };
type Options = { lots: Lot[]; late_reasons: Option[] };
type Row = {
  id: string;
  source_lot_code: string;
  supplier_lot_code: string;
  supplier_name: string | null;
  article_name: string;
  variety: string | null;
  base_unit: string;
  ripe_lot_code: string | null;
  unripe_lot_code: string | null;
  ripe_quantity: string;
  unripe_quantity: string;
  rotten_quantity: string;
  damaged_quantity: string;
  sorted_quantity: string;
  good_pct: string | null;
  occurred_at: string;
  username: string | null;
  late: boolean;
};
const big = { fontSize: "1.05em", padding: "8px 12px", minHeight: 40 };
const FIELDS: { name: keyof Row; label: string; hint: string; color: string }[] = [
  { name: "ripe_quantity", label: "Mûrs", hint: "vers le lavage", color: "var(--ok, #2f7d4f)" },
  { name: "unripe_quantity", label: "Pas mûrs", hint: "vers le mûrissement", color: "var(--warn, #c9a227)" },
  { name: "damaged_quantity", label: "Abîmés", hint: "écartés", color: "#d9822b" },
  { name: "rotten_quantity", label: "Pourris", hint: "écartés", color: "var(--bad, #b3261e)" },
];
const num = (v: FormDataEntryValue | null) => String(v || "0").replace(",", ".").trim() || "0";

function SortBar({ row }: { row: Row }) {
  // Barre horizontale empilee : la repartition du tri, comme un graphique de rendement matiere.
  const total = Number(row.sorted_quantity) || 1;
  return (
    <div style={{ display: "flex", height: 14, borderRadius: 4, overflow: "hidden", minWidth: 160 }} aria-hidden>
      {FIELDS.map((f) => {
        const value = Number(row[f.name]);
        return value > 0 ? <span key={f.name} title={`${f.label} : ${withUnit(String(row[f.name]), row.base_unit)}`} style={{ width: `${(value * 100) / total}%`, background: f.color }} /> : null;
      })}
    </div>
  );
}

function SortForm({ options, onDone }: { options: Options; onDone: (message: string) => void }) {
  const [lotId, setLotId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const lot = options.lots.find((l) => l.id === lotId);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const form = new FormData(event.currentTarget);
    const payload: Record<string, unknown> = { lot: lotId, ...lateFields(form) };
    for (const f of FIELDS) payload[f.name] = num(form.get(f.name));
    try {
      const row = await api<Row>("lots/sorts/", { method: "POST", body: JSON.stringify(payload) });
      const parts = [
        row.ripe_lot_code && `lot ${row.ripe_lot_code} (mûrs, vers le lavage)`,
        row.unripe_lot_code && `lot ${row.unripe_lot_code} (pas mûrs, vers le mûrissement)`,
      ].filter(Boolean);
      onDone(`Tri du lot ${row.source_lot_code} enregistré. ${parts.length ? `Créé : ${parts.join(" et ")}.` : "Tout est écarté."}`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "grid", gap: 10, border: "1px solid var(--line)", borderRadius: "var(--radius)", background: "var(--surface)", padding: 12 }}>
      <label>
        Lot reçu{" "}
        <select value={lotId} onChange={(e) => setLotId(e.target.value)} required style={{ ...big, maxWidth: 480 }}>
          <option value="" disabled>
            (choisir)
          </option>
          {options.lots.map((l) => (
            <option key={l.id} value={l.id}>
              {l.code} · {l.article_name} · {withUnit(l.balance, l.base_unit)}
            </option>
          ))}
        </select>
      </label>
      {options.lots.length === 0 && <p>Aucun lot reçu à trier.</p>}
      {lot && (
        <>
          <p style={{ margin: 0 }}>
            <OrganicBadge status={lot.organic_status} /> Reste à trier : <strong>{withUnit(lot.balance, lot.base_unit)}</strong>. Ce qui n&apos;est pas saisi reste dans le lot reçu.
          </p>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(170px, 1fr))", gap: 10 }}>
            {FIELDS.map((f) => (
              <label key={f.name}>
                <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, background: f.color, marginRight: 6 }} />
                {f.label} <small style={{ color: "var(--muted)" }}>({f.hint})</small>
                <br />
                <input name={f.name} inputMode="decimal" defaultValue="" placeholder="0" style={{ ...big, width: 110 }} /> {lot.base_unit}
              </label>
            ))}
          </div>
          <LateEntry reasons={options.late_reasons} />
          <div>
            <button type="submit" style={big}>
              Enregistrer le tri
            </button>
          </div>
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

export default function Tri() {
  const [options, setOptions] = useState<Options | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);
  const load = useCallback(() => {
    api<Options>("lots/sorts/options/").then(setOptions).catch((e) => setError(errorText(e)));
    api<Row[]>("lots/sorts/").then(setRows).catch((e) => setError(errorText(e)));
  }, []);
  useEffect(load, [load]);
  return (
    <main>
      <h1>Tri à la réception</h1>
      <p>Les fruits reçus sont triés : pourris et abîmés écartés, mûrs vers le lavage, pas mûrs vers le mûrissement. Chaque partie garde le lien avec le lot reçu.</p>
      {message && <p className="notice" role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
      <div className="work-split split-xl">
        <div className="work-form">
          <h2>Trier un lot reçu</h2>
          {options === null ? (
            <p>Chargement...</p>
          ) : (
            <SortForm
              key={formKey}
              options={options}
              onDone={(text) => {
                setMessage(text);
                setFormKey((k) => k + 1);
                load();
              }}
            />
          )}
        </div>
        <div className="work-list">
          <h2>Derniers tris</h2>
          <p style={{ display: "flex", gap: 14, flexWrap: "wrap", margin: "0 0 8px" }}>
            {FIELDS.map((f) => (
              <small key={f.name}>
                <span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2, background: f.color, marginRight: 4 }} />
                {f.label}
              </small>
            ))}
          </p>
          {rows.length === 0 ? (
            <p>Aucun tri.</p>
          ) : (
            <table style={{ width: "100%" }}>
              <thead>
                <tr style={{ textAlign: "left" }}>
                  <th>Date</th>
                  <th>Lot reçu</th>
                  <th>Répartition</th>
                  <th className="num">Trié</th>
                  <th className="num">Bons</th>
                  <th>Lots créés</th>
                  <th>Par</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={r.id} style={{ verticalAlign: "top" }}>
                    <td>
                      {when(r.occurred_at)} <LateFlag late={r.late} />
                    </td>
                    <td>
                      <strong>{r.source_lot_code}</strong>
                      <br />
                      <small>
                        {r.article_name}
                        {r.variety ? ` · ${r.variety}` : ""}
                      </small>
                    </td>
                    <td>
                      <SortBar row={r} />
                      <small>
                        {FIELDS.filter((f) => Number(r[f.name]) > 0)
                          .map((f) => `${f.label} ${withUnit(String(r[f.name]), r.base_unit)}`)
                          .join(", ")}
                      </small>
                    </td>
                    <td className="num">{withUnit(r.sorted_quantity, r.base_unit)}</td>
                    <td className="num">{r.good_pct ? `${r.good_pct.replace(".", ",")} %` : ""}</td>
                    <td>
                      {r.ripe_lot_code && <div>{r.ripe_lot_code} mûrs</div>}
                      {r.unripe_lot_code && <div>{r.unripe_lot_code} pas mûrs</div>}
                    </td>
                    <td>
                      <Person username={r.username} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </main>
  );
}
