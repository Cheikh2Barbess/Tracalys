"use client";

// Seuils de stock par article : minimum (rupture proche), stock de securite, maximum (surstock), en unite de base.
// Regles par l'Admin, pour toute l'entreprise ou site par site. Les autres roles lisent. Case vide = pas de seuil.
// Le tableau de bord (tuile « Niveaux de stock ») compare le stock utilisable a ces seuils.
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/AppShell";
import { errorText, unitLabel, withUnit } from "@/components/Codes";
import { SiteRef, initialSite, storeSite, withSite } from "@/components/SiteFilter";
import { Status, StatusBadge } from "@/components/Status";
import { api } from "@/lib/api";

type Row = {
  id: string;
  code: string;
  name: string;
  article_type: string;
  unit: string;
  stock: string;
  daily_exits: string | null;
  cover_days: string | null;
  minimum: string | null;
  safety: string | null;
  maximum: string | null;
  status: Status | null;
  status_label: string;
};
type Payload = { site: SiteRef | null; sites: SiteRef[]; site_locked: boolean; window_days: number; articles: Row[] };
type Draft = { minimum: string; safety: string; maximum: string };

const TYPE_LABELS: Record<string, string> = { matiere: "Matières", emballage: "Emballages", semi_fini: "Semi-finis", fini: "Produits finis" };
const FIELDS: { key: keyof Draft; label: string }[] = [
  { key: "minimum", label: "Minimum" },
  { key: "safety", label: "Sécurité" },
  { key: "maximum", label: "Maximum" },
];

const show = (v: string | null) => (v === null ? "" : String(Number(v)).replace(".", ","));
const draftOf = (r: Row): Draft => ({ minimum: show(r.minimum), safety: show(r.safety), maximum: show(r.maximum) });
const toApi = (v: string) => {
  const t = v.trim().replace(/\s/g, "").replace(",", ".");
  return t === "" ? null : t;
};

export default function StockLevels() {
  const { me } = useSession();
  const [data, setData] = useState<Payload | null>(null);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [site, setSite] = useState<string | null>(null);
  useEffect(() => setSite(initialSite()), []);

  const load = useCallback(() => {
    if (site === null) return;
    api<Payload>(withSite("dashboard/stock-levels/", site))
      .then((d) => {
        setData(d);
        setDrafts(Object.fromEntries(d.articles.map((r) => [r.id, draftOf(r)])));
      })
      .catch((e) => setError(errorText(e)));
  }, [site]);
  useEffect(() => {
    if (me) load();
  }, [me, load]);

  async function save(row: Row) {
    setError(null);
    setMessage(null);
    const d = drafts[row.id];
    try {
      const saved = await api<Row>("dashboard/stock-levels/", {
        method: "PUT",
        body: JSON.stringify({ article: row.id, site: data?.site?.id || null, minimum: toApi(d.minimum), safety: toApi(d.safety), maximum: toApi(d.maximum) }),
      });
      setData((p) => (p ? { ...p, articles: p.articles.map((a) => (a.id === saved.id ? saved : a)) } : p));
      setDrafts((p) => ({ ...p, [saved.id]: draftOf(saved) }));
      const none = saved.minimum === null && saved.safety === null && saved.maximum === null;
      setMessage(`${none ? "Seuils retirés" : "Seuils enregistrés"} pour « ${row.name} »${data?.site ? ` (${data.site.name})` : ""}.`);
    } catch (e) {
      setError(errorText(e));
    }
  }

  if (!me) return null;
  const isAdmin = me.role === "admin";
  const groups = Object.keys(TYPE_LABELS)
    .map((t) => ({ type: t, rows: (data?.articles || []).filter((r) => r.article_type === t) }))
    .filter((g) => g.rows.length);
  const changed = (r: Row) => {
    const d = drafts[r.id];
    return d && FIELDS.some((f) => d[f.key] !== draftOf(r)[f.key]);
  };

  return (
    <main>
      <p>
        <Link href="/dashboard">Retour au tableau de bord</Link>
      </p>
      <h1>Seuils de stock</h1>
      <p style={{ maxWidth: 820 }}>
        Par article, dans son unité : un <strong>minimum</strong> (en dessous, rouge : risque de rupture), un <strong>stock de sécurité</strong>{" "}
        (en dessous, jaune) et un <strong>maximum</strong> (au-dessus, jaune : surstock). Minimum, puis sécurité, puis maximum, du plus petit au plus
        grand. Case vide : pas de seuil. Le stock compté est le stock utilisable (lots disponibles, non périmés).
        {data && ` La couverture divise ce stock par les sorties moyennes par jour des ${data.window_days} derniers jours (consommations et expéditions).`}
        {!isAdmin && " Seul l'administrateur modifie les seuils."}
      </p>
      {data && data.sites.length > 1 && !data.site_locked && (
        <>
          <p style={{ maxWidth: 820 }} className="muted">
            Plusieurs sites : les seuils de l&apos;entreprise s&apos;appliquent au stock de tous les sites additionnés, ceux d&apos;un site à son seul stock.
          </p>
          <label style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            Seuils de
            <select
              value={data.site?.id || ""}
              onChange={(e) => {
                storeSite(e.target.value);
                setSite(e.target.value);
              }}
            >
              <option value="">Toute l&apos;entreprise</option>
              {data.sites.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.name}
                </option>
              ))}
            </select>
          </label>
        </>
      )}
      {data?.site_locked && data.site && <p className="muted">Seuils du site {data.site.name}.</p>}
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {!data && !error && <p>Chargement...</p>}
      {data && !groups.length && <p>Aucun article actif. Créez d&apos;abord les articles dans les référentiels.</p>}
      {groups.map((g) => (
        <section key={g.type} className="detail-block">
          <h3 className="detail-answer">{TYPE_LABELS[g.type]}</h3>
          <div className="table-wrap">
            <table className="detail-table stock-levels">
              <thead>
                <tr>
                  <th>Article</th>
                  <th className="num">Stock utilisable</th>
                  <th className="num">Sorties par jour</th>
                  <th className="num">Couverture</th>
                  {FIELDS.map((f) => (
                    <th key={f.key} className="num">
                      {f.label}
                    </th>
                  ))}
                  <th>État</th>
                  {isAdmin && <th />}
                </tr>
              </thead>
              <tbody>
                {g.rows.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <strong>{r.name}</strong>
                      <br />
                      <small className="muted">
                        {r.code}, en {unitLabel(r.unit, 2)}
                      </small>
                    </td>
                    <td className="num">{withUnit(r.stock, r.unit)}</td>
                    <td className="num">{r.daily_exits === null ? "Aucune" : withUnit(Number(r.daily_exits).toFixed(1), r.unit)}</td>
                    <td className="num">{r.cover_days === null ? "Sans sortie" : `${show(r.cover_days)} jours`}</td>
                    {FIELDS.map((f) => (
                      <td key={f.key} className="num">
                        {isAdmin ? (
                          <input
                            inputMode="decimal"
                            aria-label={`${f.label}, ${r.name}`}
                            value={drafts[r.id]?.[f.key] ?? ""}
                            onChange={(e) => setDrafts((p) => ({ ...p, [r.id]: { ...p[r.id], [f.key]: e.target.value } }))}
                          />
                        ) : r[f.key] === null ? (
                          "Aucun"
                        ) : (
                          withUnit(r[f.key]!, r.unit)
                        )}
                      </td>
                    ))}
                    <td>{r.status ? <StatusBadge status={r.status} text={r.status_label} /> : <span className="muted">Pas de seuil</span>}</td>
                    {isAdmin && (
                      <td>
                        <button type="button" onClick={() => save(r)} disabled={!changed(r)}>
                          Enregistrer
                        </button>
                      </td>
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ))}
    </main>
  );
}
