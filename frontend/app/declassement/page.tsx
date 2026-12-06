"use client";

// Declassement : des morceaux non conformes d'un lot deviennent un autre produit (ex. brisures). Le nouveau lot est
// l'enfant du lot d'origine : la tracabilite jusqu'a la parcelle est gardee. Motif choisi dans une liste fermee.
import { FormEvent, useCallback, useEffect, useState } from "react";
import { CodePicker, LateEntry, LateFlag, Option, OrganicBadge, errorText, lateFields, when, withUnit } from "@/components/Codes";
import { Person } from "@/components/Person";
import { api } from "@/lib/api";

type Lot = { id: string; code: string; article: string; article_name: string; base_unit: string; balance: string; organic_status: string };
type Target = { id: string; code: string; name: string; base_unit: string };
type Options = { lots: Lot[]; articles: Target[]; reasons: Option[]; late_reasons: Option[] };
type Row = {
  id: string;
  source_lot_code: string;
  source_article_name: string;
  lot_code: string;
  article_name: string;
  base_unit: string;
  organic_status: string;
  quantity: string;
  reason: string;
  occurred_at: string;
  username: string | null;
  late: boolean;
};
const big = { fontSize: "1.05em", padding: "8px 12px", minHeight: 40 };

function DowngradeForm({ options, onDone }: { options: Options; onDone: (message: string) => void }) {
  const [lotId, setLotId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const lot = options.lots.find((l) => l.id === lotId);
  const targets = options.articles.filter((a) => lot && a.id !== lot.article && a.base_unit === lot.base_unit);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const form = new FormData(event.currentTarget);
    const payload: Record<string, unknown> = {
      target_article: form.get("target_article"),
      quantity: String(form.get("quantity") || "").replace(",", ".").trim(),
      reason_code: form.get("reason_code"),
      comment: form.get("comment") || "",
      ...lateFields(form),
    };
    try {
      const row = await api<Row>(`lots/${lotId}/downgrade/`, { method: "POST", body: JSON.stringify(payload) });
      onDone(`Lot ${row.lot_code} créé : ${withUnit(row.quantity, row.base_unit)} de ${row.article_name}, issu du lot ${row.source_lot_code}.`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "grid", gap: 10, border: "1px solid var(--line)", borderRadius: "var(--radius)", background: "var(--surface)", padding: 12 }}>
      <label>
        Lot d&apos;origine{" "}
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
      {lot && (
        <>
          <p style={{ margin: 0 }}>
            <OrganicBadge status={lot.organic_status} /> Le lot déclassé garde le statut bio, le site et la date limite du lot d&apos;origine.
          </p>
          <label>
            Devient le produit{" "}
            <select name="target_article" required defaultValue="" style={big}>
              <option value="" disabled>
                (choisir)
              </option>
              {targets.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.code} {a.name}
                </option>
              ))}
            </select>
          </label>
          {targets.length === 0 && <p role="alert">Aucun autre produit dans la même unité : créez-le dans les référentiels.</p>}
          <label>
            Quantité déclassée <input name="quantity" required inputMode="decimal" style={{ ...big, width: 100 }} /> {lot.base_unit}{" "}
            <small style={{ color: "var(--muted)" }}>(stock du lot : {withUnit(lot.balance, lot.base_unit)})</small>
          </label>
          <CodePicker options={options.reasons} label="Motif" name="reason_code" commentName="comment" />
          <LateEntry reasons={options.late_reasons} />
          <div>
            <button type="submit" style={big}>
              Déclasser
            </button>
          </div>
        </>
      )}
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

export default function Declassement() {
  const [options, setOptions] = useState<Options | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);
  const load = useCallback(() => {
    api<Options>("lots/downgrades/options/").then(setOptions).catch((e) => setError(errorText(e)));
    api<Row[]>("lots/downgrades/").then(setRows).catch((e) => setError(errorText(e)));
  }, []);
  useEffect(load, [load]);
  return (
    <main>
      <h1>Déclassement</h1>
      <p>Les morceaux non conformes d&apos;un lot deviennent un autre produit. Le nouveau lot reste relié au lot d&apos;origine.</p>
      {message && <p className="notice" role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
      <div className="work-split split-xl">
        <div className="work-form">
          <h2>Déclasser une partie d&apos;un lot</h2>
          {options === null ? (
            <p>Chargement...</p>
          ) : (
            <DowngradeForm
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
          <h2>Derniers déclassements</h2>
          {rows.length === 0 ? (
            <p>Aucun déclassement.</p>
          ) : (
            <table style={{ width: "100%" }}>
              <thead>
                <tr style={{ textAlign: "left" }}>
                  <th>Date</th>
                  <th>Lot d&apos;origine</th>
                  <th>Nouveau lot</th>
                  <th className="num">Quantité</th>
                  <th>Motif</th>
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
                      {r.source_lot_code}
                      <br />
                      <small>{r.source_article_name}</small>
                    </td>
                    <td>
                      <strong>{r.lot_code}</strong> <OrganicBadge status={r.organic_status} />
                      <br />
                      <small>{r.article_name}</small>
                    </td>
                    <td className="num">{withUnit(r.quantity, r.base_unit)}</td>
                    <td>{r.reason}</td>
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
