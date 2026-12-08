"use client";

// Analyses de laboratoire par lot : un echantillon part au labo (analyse choisie dans une liste), puis son resultat
// arrive. Un resultat non conforme bloque le lot. Option du client : pas d'expedition sans resultat conforme
// (le pilote recoit les resultats avant le depart du conteneur). Une erreur se corrige par un nouvel echantillon.
import { FormEvent, useCallback, useEffect, useState } from "react";
import { CodePicker, LateEntry, Option, errorText, when } from "@/components/Codes";
import { Person } from "@/components/Person";
import { useSession } from "@/components/AppShell";
import { api } from "@/lib/api";

type LotOption = { id: string; code: string; article_code: string; article_name: string; status: string; site_name: string | null };
type Options = {
  active: boolean;
  required_before_shipping: boolean;
  analyses: Option[];
  laboratories: { id: string; label: string }[];
  lots: LotOption[];
  late_reasons: Option[];
};
type Sample = {
  id: string;
  lot_id: string;
  lot_code: string;
  lot_status: string;
  article_name: string;
  site_name: string | null;
  analysis_label: string;
  laboratory: string | null;
  sample_ref: string;
  sampled_at: string;
  username: string | null;
  result: null | { result: string; label: string; report_ref: string; comment: string; received_at: string; username: string | null };
};
const big = { fontSize: "1.05em", padding: "8px 12px", minHeight: 40 };

// La date reelle saisie apres coup s'appelle sampled_at (envoi) ou received_at (resultat) dans l'API.
function lateAs(form: FormData, key: string): Record<string, string> {
  const occurred = String(form.get("occurred_at") || "");
  if (!occurred) return {};
  return {
    [key]: new Date(occurred).toISOString(),
    late_reason_code: String(form.get("late_reason_code") || ""),
    late_comment: String(form.get("late_comment") || ""),
  };
}

function SampleForm({ options, onDone }: { options: Options; onDone: (text: string) => void }) {
  const [error, setError] = useState<string | null>(null);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const form = new FormData(event.currentTarget);
    const payload = {
      lot: form.get("lot"),
      analysis_code: form.get("analysis_code"),
      comment: form.get("comment") || "",
      laboratory: form.get("laboratory") || null,
      sample_ref: String(form.get("sample_ref") || "").trim(),
      ...lateAs(form, "sampled_at"),
    };
    try {
      const row = await api<Sample>("lab/samples/", { method: "POST", body: JSON.stringify(payload) });
      onDone(`Échantillon du lot ${row.lot_code} envoyé : ${row.analysis_label}.`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "grid", gap: 10, border: "1px solid var(--line)", borderRadius: "var(--radius)", background: "var(--surface)", padding: 12 }}>
      <label>
        Lot{" "}
        <select name="lot" required defaultValue="" style={{ ...big, maxWidth: 480 }}>
          <option value="" disabled>
            (choisir)
          </option>
          {options.lots.map((l) => (
            <option key={l.id} value={l.id}>
              {l.code} · {l.article_name}
              {l.site_name ? ` · ${l.site_name}` : ""}
              {l.status === "bloque" ? " · bloqué" : ""}
            </option>
          ))}
        </select>
      </label>
      <CodePicker options={options.analyses} label="Analyse" name="analysis_code" commentName="comment" />
      <label>
        Laboratoire{" "}
        <select name="laboratory" defaultValue="" style={big}>
          <option value="">(non précisé)</option>
          {options.laboratories.map((l) => (
            <option key={l.id} value={l.id}>
              {l.label}
            </option>
          ))}
        </select>
      </label>
      {options.laboratories.length === 0 && <small style={{ color: "var(--muted)" }}>Ajoutez vos laboratoires dans Référentiels, listes de choix.</small>}
      <label>
        N° d&apos;échantillon ou de demande <input name="sample_ref" maxLength={60} style={{ ...big, width: 200 }} />
      </label>
      <LateEntry reasons={options.late_reasons} label="Date et heure d'envoi" />
      <div>
        <button type="submit" style={big}>
          Enregistrer l&apos;envoi
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function ResultForm({ sample, options, onDone }: { sample: Sample; options: Options; onDone: (text: string) => void }) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const form = new FormData(event.currentTarget);
    const payload = {
      result: value,
      report_ref: String(form.get("report_ref") || "").trim(),
      comment: String(form.get("comment") || "").trim(),
      ...lateAs(form, "received_at"),
    };
    try {
      await api(`lab/samples/${sample.id}/result/`, { method: "POST", body: JSON.stringify(payload) });
      onDone(value === "non_conforme" ? `Lot ${sample.lot_code} : non conforme, le lot est bloqué.` : `Lot ${sample.lot_code} : conforme.`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "grid", gap: 6 }}>
      <div style={{ display: "flex", gap: 12 }}>
        <label>
          <input type="radio" name="result" value="conforme" checked={value === "conforme"} onChange={() => setValue("conforme")} required /> Conforme
        </label>
        <label>
          <input type="radio" name="result" value="non_conforme" checked={value === "non_conforme"} onChange={() => setValue("non_conforme")} /> Non conforme
        </label>
      </div>
      <label>
        N° du rapport <input name="report_ref" maxLength={60} style={{ width: 140 }} />
      </label>
      {value === "non_conforme" && (
        <label>
          Ce qui est non conforme <input name="comment" required placeholder="Substance, valeur, limite" style={{ width: 240 }} />
        </label>
      )}
      <LateEntry reasons={options.late_reasons} label="Date et heure de réception du résultat" />
      <div>
        <button type="submit">Enregistrer le résultat</button>
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

export default function Labo() {
  const { me } = useSession();
  const canWrite = me?.role === "admin" || me?.role === "qualite";
  const [options, setOptions] = useState<Options | null>(null);
  const [rows, setRows] = useState<Sample[]>([]);
  const [pendingOnly, setPendingOnly] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);
  const load = useCallback(() => {
    api<Options>("lab/samples/options/").then(setOptions).catch((e) => setError(errorText(e)));
    api<Sample[]>(`lab/samples/${pendingOnly ? "?pending=1" : ""}`).then(setRows).catch((e) => setError(errorText(e)));
  }, [pendingOnly]);
  useEffect(load, [load]);
  function done(text: string) {
    setMessage(text);
    setOpen(null);
    setFormKey((k) => k + 1);
    load();
  }
  return (
    <main>
      <h1>Analyses de laboratoire</h1>
      <p>
        Un échantillon part au laboratoire, puis son résultat arrive. Un résultat non conforme bloque le lot. Pour une contre-analyse,
        envoyez un nouvel échantillon.
      </p>
      {options?.required_before_shipping && (
        <p className="notice">Réglage de votre entreprise : un lot ne part pas chez un client sans résultat conforme (sur le lot ou un lot dont il vient).</p>
      )}
      {message && <p className="notice" role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
      <div className="work-split split-xl">
        {canWrite && (
          <div className="work-form">
            <h2>Envoyer un échantillon</h2>
            {options === null ? <p>Chargement...</p> : <SampleForm key={formKey} options={options} onDone={done} />}
          </div>
        )}
        <div className="work-list">
          <h2>Échantillons</h2>
          <label>
            <input type="checkbox" checked={pendingOnly} onChange={(e) => setPendingOnly(e.target.checked)} /> Seulement les résultats attendus
          </label>
          {rows.length === 0 ? (
            <p>Aucun échantillon.</p>
          ) : (
            <table style={{ width: "100%" }}>
              <thead>
                <tr style={{ textAlign: "left" }}>
                  <th>Envoi</th>
                  <th>Lot</th>
                  <th>Analyse</th>
                  <th>Laboratoire</th>
                  <th>Résultat</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((s) => (
                  <tr key={s.id} style={{ verticalAlign: "top" }}>
                    <td>
                      {when(s.sampled_at)}
                      <br />
                      <Person username={s.username} />
                    </td>
                    <td>
                      <strong>{s.lot_code}</strong>
                      <br />
                      <small>{s.article_name}</small>
                    </td>
                    <td>{s.analysis_label}</td>
                    <td>
                      {s.laboratory || ""}
                      {s.sample_ref && <small> · {s.sample_ref}</small>}
                    </td>
                    <td>
                      {s.result ? (
                        <>
                          <span style={{ color: s.result.result === "conforme" ? "var(--ok, #067647)" : "#b00020", fontWeight: 600 }}>
                            {s.result.label}
                          </span>
                          {s.result.report_ref && <small> · {s.result.report_ref}</small>}
                          {s.result.comment && (
                            <>
                              <br />
                              <small>{s.result.comment}</small>
                            </>
                          )}
                          <br />
                          <small>{when(s.result.received_at)}</small>
                        </>
                      ) : canWrite && options ? (
                        open === s.id ? (
                          <ResultForm sample={s} options={options} onDone={done} />
                        ) : (
                          <button onClick={() => setOpen(s.id)}>Saisir le résultat</button>
                        )
                      ) : (
                        <span style={{ color: "#8a5a00" }}>Attendu</span>
                      )}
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
