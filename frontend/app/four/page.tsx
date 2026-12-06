"use client";

// Fiche four du jour, comme la fiche papier du pilote : un chariot entre dans un four (claies, temperature et
// humidite de l'air), puis en sort avec les memes releves. Un four ne melange jamais deux fruits : l'API refuse
// un chariot d'un autre fruit tant qu'un chariot est dedans. Saisie au poste, sans texte libre.
import { FormEvent, useCallback, useEffect, useState } from "react";
import { CodePicker, LateEntry, LateFlag, Option, OrganicBadge, errorText, lateFields, when } from "@/components/Codes";
import { Person } from "@/components/Person";
import { StatusBadge } from "@/components/Status";
import { api } from "@/lib/api";

type Dryer = { id: string; code: string; name: string; site_name: string | null; inside_article: string | null };
type LotOption = { id: string; code: string; article_id: string; article_name: string; organic_status: string };
type Options = { dryers: Dryer[]; lots: LotOption[]; cancel_reasons: Option[]; late_reasons: Option[] };
type Trolley = {
  id: string;
  equipment_id: string;
  equipment_code: string;
  equipment_name: string;
  lot_id: string;
  lot_code: string;
  article_name: string;
  trolley_code: string;
  tray_count: number;
  loaded_at: string;
  temp_in_c: string;
  rh_in_pct: string;
  unloaded_at: string | null;
  temp_out_c: string | null;
  rh_out_pct: string | null;
  duration_hours: number | null;
  username: string | null;
  unloaded_by: string | null;
  late: boolean;
  cancelled: { at: string; by: string | null; reason: string } | null;
};

const dec = (v: FormDataEntryValue | null) => String(v || "").replace(",", ".").trim();
const big = { fontSize: "1.05em", padding: "8px 12px", minHeight: 40 };

function LoadForm({ options, onDone }: { options: Options; onDone: (message: string) => void }) {
  const [dryerId, setDryerId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const dryer = options.dryers.find((d) => d.id === dryerId);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const form = new FormData(event.currentTarget);
    const payload: Record<string, unknown> = {
      equipment: dryerId,
      lot: form.get("lot"),
      trolley_code: String(form.get("trolley_code") || "").trim(),
      tray_count: Number(form.get("tray_count")),
      temp_in_c: dec(form.get("temp_in_c")),
      rh_in_pct: dec(form.get("rh_in_pct")),
    };
    // Saisie apres coup : la date reelle est l'heure d'entree du chariot.
    const { occurred_at, ...late } = lateFields(form);
    if (occurred_at) Object.assign(payload, { loaded_at: occurred_at, ...late });
    try {
      const t = await api<Trolley>("production/trolleys/", { method: "POST", body: JSON.stringify(payload) });
      onDone(`Chariot ${t.trolley_code} entré dans ${t.equipment_code} (lot ${t.lot_code}, ${t.tray_count} claies).`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "grid", gap: 10, border: "1px solid var(--line)", borderRadius: "var(--radius)", background: "var(--surface)", padding: 12 }}>
      <label>
        Four{" "}
        <select value={dryerId} onChange={(e) => setDryerId(e.target.value)} required style={big}>
          <option value="" disabled>
            (choisir)
          </option>
          {options.dryers.map((d) => (
            <option key={d.id} value={d.id}>
              {d.code} {d.name}
              {d.inside_article ? ` · contient ${d.inside_article}` : " · vide"}
            </option>
          ))}
        </select>
      </label>
      {dryer?.inside_article && (
        <p className="notice" role="status" style={{ margin: 0 }}>
          Ce four contient déjà {dryer.inside_article} : seul ce fruit peut y entrer tant qu&apos;un chariot est dedans.
        </p>
      )}
      <label>
        Lot chargé{" "}
        <select name="lot" required defaultValue="" style={{ ...big, maxWidth: 480 }}>
          <option value="" disabled>
            (choisir)
          </option>
          {options.lots
            .filter((l) => !dryer?.inside_article || l.article_name === dryer.inside_article)
            .map((l) => (
              <option key={l.id} value={l.id}>
                {l.code} · {l.article_name}
              </option>
            ))}
        </select>
      </label>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
        <label>
          Chariot <input name="trolley_code" required maxLength={20} style={{ ...big, width: 90, textTransform: "uppercase" }} />
        </label>
        <label>
          Claies <input name="tray_count" required inputMode="numeric" style={{ ...big, width: 70 }} />
        </label>
        <label>
          Température entrée <input name="temp_in_c" required inputMode="decimal" style={{ ...big, width: 70 }} /> °C
        </label>
        <label>
          Humidité entrée <input name="rh_in_pct" required inputMode="decimal" style={{ ...big, width: 70 }} /> %
        </label>
      </div>
      <LateEntry reasons={options.late_reasons} />
      <div>
        <button type="submit" style={big}>
          Enregistrer l&apos;entrée
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
    </form>
  );
}

function UnloadForm({ trolley, onDone }: { trolley: Trolley; onDone: (message: string) => void }) {
  const [error, setError] = useState<string | null>(null);
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const form = new FormData(event.currentTarget);
    try {
      await api(`production/trolleys/${trolley.id}/unload/`, {
        method: "POST",
        body: JSON.stringify({ temp_out_c: dec(form.get("temp_out_c")), rh_out_pct: dec(form.get("rh_out_pct")) }),
      });
      onDone(`Chariot ${trolley.trolley_code} sorti de ${trolley.equipment_code}.`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "flex", flexWrap: "wrap", gap: 6, alignItems: "center" }}>
      <input name="temp_out_c" aria-label="Température sortie" placeholder="°C" required inputMode="decimal" style={{ width: 60 }} />
      <input name="rh_out_pct" aria-label="Humidité sortie" placeholder="%" required inputMode="decimal" style={{ width: 60 }} />
      <button type="submit">Sortie</button>
      {error && <span role="alert">{error}</span>}
    </form>
  );
}

function CancelForm({ trolley, reasons, onDone }: { trolley: Trolley; reasons: Option[]; onDone: (message: string) => void }) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!open) return <button onClick={() => setOpen(true)}>Annuler</button>;
  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      await api(`production/trolleys/${trolley.id}/cancel/`, {
        method: "POST",
        body: JSON.stringify({ reason_code: form.get("reason_code"), comment: form.get("comment") || "" }),
      });
      onDone(`Chariot ${trolley.trolley_code} annulé.`);
    } catch (e) {
      setError(errorText(e));
    }
  }
  return (
    <form onSubmit={onSubmit} style={{ display: "grid", gap: 4 }}>
      <CodePicker options={reasons} label="Motif" name="reason_code" commentName="comment" />
      <span>
        <button type="submit">Confirmer</button> <button type="button" onClick={() => setOpen(false)}>Retour</button>
      </span>
      {error && <span role="alert">{error}</span>}
    </form>
  );
}

export default function FicheFour() {
  const [options, setOptions] = useState<Options | null>(null);
  const [rows, setRows] = useState<Trolley[]>([]);
  const [day, setDay] = useState(() => new Date().toLocaleDateString("sv-SE"));
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);

  const load = useCallback(() => {
    api<Options>("production/trolleys/options/").then(setOptions).catch((e) => setError(errorText(e)));
    api<Trolley[]>(`production/trolleys/?day=${day}`).then(setRows).catch((e) => setError(errorText(e)));
  }, [day]);
  useEffect(load, [load]);

  function done(text: string) {
    setMessage(text);
    setFormKey((k) => k + 1);
    load();
  }

  return (
    <main>
      <h1>Fiche four</h1>
      <p>
        Chaque chariot qui entre dans un four, puis qui en sort : nombre de claies, température et humidité de l&apos;air. Pas de
        mélange de fruits dans un four.
      </p>
      {message && <p className="notice" role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
      <div className="work-split split-xl">
        <div className="work-form">
          <h2>Entrée d&apos;un chariot</h2>
          {options === null ? (
            <p>Chargement...</p>
          ) : options.dryers.length === 0 ? (
            <p>Aucun four : créez-en un dans les référentiels (équipement de type « Séchoir ou four »).</p>
          ) : (
            <LoadForm key={formKey} options={options} onDone={done} />
          )}
        </div>
        <div className="work-list">
          <h2>
            Fiche du{" "}
            <input type="date" value={day} onChange={(e) => setDay(e.target.value)} aria-label="Jour de la fiche" />
          </h2>
          {rows.length === 0 ? (
            <p>Aucun chariot ce jour-là.</p>
          ) : (
            <table style={{ width: "100%" }}>
              <thead>
                <tr style={{ textAlign: "left" }}>
                  <th>Four</th>
                  <th>Chariot</th>
                  <th>Lot</th>
                  <th className="num">Claies</th>
                  <th>Entrée</th>
                  <th>Sortie</th>
                  <th>Par</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.id} style={{ verticalAlign: "top", opacity: t.cancelled ? 0.6 : 1 }}>
                    <td>{t.equipment_code}</td>
                    <td>
                      <strong>{t.trolley_code}</strong>
                    </td>
                    <td>
                      {t.lot_code}
                      <br />
                      <small>{t.article_name}</small>
                    </td>
                    <td className="num">{t.tray_count}</td>
                    <td>
                      {when(t.loaded_at)}
                      <br />
                      <small>
                        {t.temp_in_c} °C, {t.rh_in_pct} %
                      </small>{" "}
                      <LateFlag late={t.late} />
                    </td>
                    <td>
                      {t.cancelled ? (
                        <StatusBadge status="info" text={`Annulé : ${t.cancelled.reason}`} />
                      ) : t.unloaded_at ? (
                        <>
                          {when(t.unloaded_at)}
                          <br />
                          <small>
                            {t.temp_out_c} °C, {t.rh_out_pct} %, {t.duration_hours?.toLocaleString("fr-FR")} h
                          </small>
                        </>
                      ) : (
                        <UnloadForm trolley={t} onDone={done} />
                      )}
                    </td>
                    <td>
                      <Person username={t.username} />
                    </td>
                    <td>{!t.cancelled && options && <CancelForm trolley={t} reasons={options.cancel_reasons} onDone={done} />}</td>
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
