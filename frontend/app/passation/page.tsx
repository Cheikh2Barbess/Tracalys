"use client";

// Passation de poste : l'equipe sortante choisit son poste et des points dans une liste (lot ou equipement a
// surveiller, nettoyage a faire...). Tracalys joint un resume fige du poste (declarations, arrets, lots bloques,
// actions ouvertes). L'equipe entrante en prend connaissance. Une passation ne se modifie pas : une correction est
// une nouvelle passation. L'Admin active les postes de l'entreprise et regle leurs heures.
import { FormEvent, useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/AppShell";
import { Option, errorText, when } from "@/components/Codes";
import { Icon } from "@/components/Icon";
import { StatusBadge } from "@/components/Status";
import { api } from "@/lib/api";

type Point = { code: string; label: string; needs: "" | "lot" | "equipment" | "comment" };
type Options = {
  shifts: Option[];
  current_shift: string;
  points: Point[];
  lots: { id: string; code: string; article_name: string; status: string }[];
  equipment: { id: string; code: string; name: string }[];
  sites: { id: string; name: string }[];
};
type Summary = {
  window: { start: string; end: string };
  runs: { count: number; by_step: { label: string; count: number; kg: string; unit: string }[] };
  stops: { count: number; unplanned_hours: number };
  ongoing_stops: { equipment: string; cause: string; since: string }[];
  blocked_lots: { count: number; codes: string[] };
  open_actions: { count: number; overdue: number };
};
type Handover = {
  id: string;
  shift: string;
  shift_label: string;
  shift_start: string;
  shift_end: string;
  site: { id: string; name: string } | null;
  author: string | null;
  author_name: string | null;
  created_at: string;
  points: { code: string; label: string }[];
  summary: Summary;
  acknowledged: { by: string | null; name: string | null; at: string } | null;
};
type ShiftRow = { code: string; name: string; is_active: boolean; start: string; end: string; label: string; default_hours: boolean };

const WRITERS = ["admin", "production", "qualite", "operateur"];
const num = (v: string | number) => Number(v).toLocaleString("fr-FR", { maximumFractionDigits: 1 });

export default function PassationPage() {
  const { me } = useSession();
  const [options, setOptions] = useState<Options | null>(null);
  const [rows, setRows] = useState<Handover[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [settings, setSettings] = useState(false);
  const [formKey, setFormKey] = useState(0);

  const load = useCallback(() => {
    api<Options>("production/handovers/options/").then(setOptions).catch((e) => setError(errorText(e)));
    api<Handover[]>("production/handovers/").then(setRows).catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => {
    if (me) load();
  }, [me, load]);

  if (!me) return null;
  const canWrite = WRITERS.includes(me.role);
  const isAdmin = me.role === "admin";

  async function acknowledge(h: Handover) {
    setError(null);
    try {
      await api(`production/handovers/${h.id}/ack/`, { method: "POST", body: "{}" });
      setMessage(`Passation du poste ${h.shift_label} lue.`);
      load();
    } catch (e) {
      setError(errorText(e));
    }
  }

  return (
    <main>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
        <h1 style={{ margin: 0 }}>Passation de poste</h1>
        <span style={{ flex: 1 }} />
        {isAdmin && (
          <button type="button" onClick={() => setSettings((v) => !v)}>
            <Icon name="calendar-clock" size={16} />
            {settings ? "Fermer le réglage des postes" : "Régler les postes"}
          </button>
        )}
      </div>
      <p className="muted">
        L&apos;équipe qui part laisse ses consignes, l&apos;équipe qui arrive en prend connaissance. Tracalys joint le résumé du poste : déclarations,
        arrêts, lots bloqués, actions ouvertes. Une passation ne se modifie pas.
      </p>
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {isAdmin && settings && <ShiftSettings onSaved={load} />}
      {options && options.shifts.length === 0 && (
        <p className="notice">Aucun poste n&apos;est actif pour votre entreprise. {isAdmin ? "Activez-les avec « Régler les postes »." : "L'administrateur les active."}</p>
      )}
      {/* Grand ecran : saisie a gauche, liste a droite. Sinon l'un sous l'autre. */}
      <div className="work-split">
      <div className="work-form">
      {canWrite && options && options.shifts.length > 0 && (
        <NewHandover
          key={formKey}
          options={options}
          locked={Boolean(me.site)}
          onDone={(h) => {
            setMessage(`Passation du poste ${h.shift_label} enregistrée. L'équipe suivante la verra sur son tableau de bord.`);
            setFormKey((k) => k + 1);
            load();
          }}
        />
      )}
      </div>
      <div className="work-list">
      <section className="detail-block">
        <h2 style={{ marginTop: 0 }}>Dernières passations</h2>
        {!rows && <p>Chargement...</p>}
        {rows && rows.length === 0 && <p className="muted">Aucune passation pour le moment.</p>}
        <div className="card-grid card-grid-wide">
          {rows?.map((h) => (
            <HandoverCard key={h.id} h={h} canAck={canWrite && !h.acknowledged && h.author !== me.username} onAck={() => acknowledge(h)} />
          ))}
        </div>
      </section>
      </div>
      </div>
    </main>
  );
}

function HandoverCard({ h, canAck, onAck }: { h: Handover; canAck: boolean; onAck: () => void }) {
  const s = h.summary;
  return (
    <article className="detail-block" style={{ margin: 0, minWidth: 0 }}>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
        <strong>{h.shift_label}</strong>
        <span className="muted">
          du {when(h.shift_start)} au {when(h.shift_end)}
          {h.site ? ` · ${h.site.name}` : ""}
        </span>
        <span style={{ flex: 1 }} />
        {h.acknowledged ? (
          <StatusBadge status="ok" text={`Lue par ${h.acknowledged.name || h.acknowledged.by} le ${when(h.acknowledged.at)}`} />
        ) : (
          <StatusBadge status="warn" text="À lire par l'équipe suivante" />
        )}
      </div>
      <p className="muted" style={{ margin: "4px 0 8px" }}>
        Écrite par {h.author_name || h.author || "inconnu"} le {when(h.created_at)}
      </p>
      <ul style={{ margin: "0 0 8px", paddingLeft: 20 }}>
        {h.points.map((p, i) => (
          <li key={i}>{p.label}</li>
        ))}
      </ul>
      <div className="table-wrap">
        <table>
          <tbody>
            <tr>
              <th scope="row">Déclarations d&apos;étape</th>
              <td>
                {s.runs.count}
                {s.runs.by_step.length > 0 && ` (${s.runs.by_step.map((r) => `${r.label} : ${num(r.kg)} ${r.unit}`).join(", ")})`}
              </td>
            </tr>
            <tr>
              <th scope="row">Arrêts pendant le poste</th>
              <td>
                {s.stops.count}, dont {num(s.stops.unplanned_hours)} h non planifiées
              </td>
            </tr>
            <tr>
              <th scope="row">Arrêts encore en cours</th>
              <td>{s.ongoing_stops.length ? s.ongoing_stops.map((o) => `${o.equipment} (${o.cause}, depuis le ${when(o.since)})`).join(", ") : "Aucun"}</td>
            </tr>
            <tr>
              <th scope="row">Lots bloqués</th>
              <td>{s.blocked_lots.count ? `${s.blocked_lots.count} : ${s.blocked_lots.codes.join(", ")}${s.blocked_lots.count > s.blocked_lots.codes.length ? "..." : ""}` : "Aucun"}</td>
            </tr>
            <tr>
              <th scope="row">Actions ouvertes</th>
              <td>
                {s.open_actions.count}
                {s.open_actions.overdue ? `, dont ${s.open_actions.overdue} en retard` : ""}
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      {canAck && (
        <p style={{ marginBottom: 0 }}>
          <button type="button" className="primary" onClick={onAck}>
            <Icon name="check" size={16} />
            J&apos;ai pris connaissance
          </button>
        </p>
      )}
    </article>
  );
}

type PointRow = { code: string; lot: string; equipment: string; comment: string };

function NewHandover({ options, locked, onDone }: { options: Options; locked: boolean; onDone: (h: Handover) => void }) {
  const [shift, setShift] = useState(options.current_shift || options.shifts[0]?.code || "");
  const [site, setSite] = useState("");
  const [points, setPoints] = useState<PointRow[]>([{ code: "", lot: "", equipment: "", comment: "" }]);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const byCode = Object.fromEntries(options.points.map((p) => [p.code, p]));
  const nothing = points.some((p) => p.code === "rien_a_signaler");

  function setPoint(i: number, patch: Partial<PointRow>) {
    setPoints((old) => old.map((p, j) => (j === i ? { ...p, ...patch } : p)));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const payload: Record<string, unknown> = {
      shift,
      points: points
        .filter((p) => p.code)
        .map((p) => ({ code: p.code, lot: p.lot || null, equipment: p.equipment || null, comment: p.comment })),
    };
    if (site) payload.site = site;
    setSending(true);
    try {
      onDone(await api<Handover>("production/handovers/", { method: "POST", body: JSON.stringify(payload) }));
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSending(false);
    }
  }

  return (
    <form onSubmit={onSubmit} className="detail-block" style={{ display: "grid", gap: 12, maxWidth: 860 }}>
      <h2 style={{ margin: 0 }}>Nouvelle passation</h2>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 12 }}>
        <label>
          <strong>1. Poste qui se termine</strong>{" "}
          <select required value={shift} onChange={(e) => setShift(e.target.value)}>
            {options.shifts.map((s) => (
              <option key={s.code} value={s.code}>
                {s.label}
              </option>
            ))}
          </select>
        </label>
        {!locked && options.sites.length > 1 && (
          <label>
            Site{" "}
            <select required value={site} onChange={(e) => setSite(e.target.value)}>
              <option value="">(choisir)</option>
              {options.sites.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <div style={{ display: "grid", gap: 8 }}>
        <strong>2. Points pour l&apos;équipe suivante</strong>
        {points.map((p, i) => {
          const needs = byCode[p.code]?.needs || "";
          return (
            <div key={i} style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
              <select required value={p.code} onChange={(e) => setPoint(i, { code: e.target.value, lot: "", equipment: "" })} aria-label={`Point ${i + 1}`} style={{ maxWidth: "100%" }}>
                <option value="">(choisir)</option>
                {options.points
                  .filter((o) => (o.code === "rien_a_signaler" ? points.length === 1 : true))
                  .map((o) => (
                    <option key={o.code} value={o.code}>
                      {o.label}
                    </option>
                  ))}
              </select>
              {needs === "lot" && (
                <select required value={p.lot} onChange={(e) => setPoint(i, { lot: e.target.value })} aria-label="Lot">
                  <option value="">(lot)</option>
                  {options.lots.map((l) => (
                    <option key={l.id} value={l.id}>
                      {l.code} · {l.article_name}
                      {l.status === "bloque" ? " (bloqué)" : ""}
                    </option>
                  ))}
                </select>
              )}
              {needs === "equipment" && (
                <select required value={p.equipment} onChange={(e) => setPoint(i, { equipment: e.target.value })} aria-label="Équipement">
                  <option value="">(équipement)</option>
                  {options.equipment.map((e) => (
                    <option key={e.id} value={e.id}>
                      {e.code} · {e.name}
                    </option>
                  ))}
                </select>
              )}
              {p.code && p.code !== "rien_a_signaler" && (
                <input
                  value={p.comment}
                  onChange={(e) => setPoint(i, { comment: e.target.value })}
                  required={needs === "comment"}
                  maxLength={500}
                  placeholder={needs === "comment" ? "Précisez" : "Précision (facultatif)"}
                  aria-label="Précision"
                  style={{ flex: "1 1 220px", minWidth: 0 }}
                />
              )}
              {points.length > 1 && (
                <button type="button" onClick={() => setPoints((old) => old.filter((_, j) => j !== i))} aria-label="Retirer ce point">
                  <Icon name="x" size={16} />
                </button>
              )}
            </div>
          );
        })}
        {!nothing && (
          <div>
            <button type="button" onClick={() => setPoints((old) => [...old, { code: "", lot: "", equipment: "", comment: "" }])}>
              <Icon name="plus" size={16} />
              Ajouter un point
            </button>
          </div>
        )}
      </div>
      <p className="muted" style={{ margin: 0 }}>
        Le résumé du poste (déclarations, arrêts, lots bloqués, actions ouvertes) est joint automatiquement.
      </p>
      {error && <p role="alert">{error}</p>}
      <div>
        <button type="submit" className="primary" disabled={sending}>
          <Icon name="check" size={16} />
          Enregistrer la passation
        </button>
      </div>
    </form>
  );
}

function ShiftSettings({ onSaved }: { onSaved: () => void }) {
  const [rows, setRows] = useState<ShiftRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    api<{ shifts: ShiftRow[] }>("production/shifts/")
      .then((d) => setRows(d.shifts))
      .catch((e) => setError(errorText(e)));
  }, []);

  function set(code: string, patch: Partial<ShiftRow>) {
    setRows((old) => old && old.map((r) => (r.code === code ? { ...r, ...patch } : r)));
  }

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!rows) return;
    setError(null);
    try {
      const d = await api<{ shifts: ShiftRow[] }>("production/shifts/", {
        method: "PUT",
        body: JSON.stringify({ shifts: rows.map((r) => ({ code: r.code, is_active: r.is_active, start: r.start, end: r.end })) }),
      });
      setRows(d.shifts);
      setMessage("Postes enregistrés. Le changement est au journal d'audit.");
      onSaved();
    } catch (e) {
      setError(errorText(e));
    }
  }

  return (
    <form onSubmit={onSubmit} className="detail-block" style={{ display: "grid", gap: 10, maxWidth: 720 }}>
      <h2 style={{ margin: 0 }}>Postes de l&apos;entreprise</h2>
      <p className="muted" style={{ margin: 0 }}>
        Cochez les postes que vous utilisez et réglez leurs heures. Un poste qui finit avant de commencer passe minuit (nuit). Les heures proposées sont des
        valeurs par défaut, à ajuster.
      </p>
      {!rows && !error && <p>Chargement...</p>}
      {rows && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Actif</th>
                <th>Poste</th>
                <th>Début</th>
                <th>Fin</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.code}>
                  <td>
                    <input type="checkbox" checked={r.is_active} onChange={(e) => set(r.code, { is_active: e.target.checked })} aria-label={`${r.name} actif`} />
                  </td>
                  <td>
                    {r.name}
                    {r.default_hours && <small className="muted"> (heures par défaut)</small>}
                  </td>
                  <td>
                    <input type="time" required value={r.start} onChange={(e) => set(r.code, { start: e.target.value })} aria-label={`Début ${r.name}`} />
                  </td>
                  <td>
                    <input type="time" required value={r.end} onChange={(e) => set(r.code, { end: e.target.value })} aria-label={`Fin ${r.name}`} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      <div>
        <button type="submit" className="primary" disabled={!rows}>
          Enregistrer les postes
        </button>
      </div>
    </form>
  );
}
