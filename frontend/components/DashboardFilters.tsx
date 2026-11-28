"use client";

// Filtres du tableau de bord (produit, equipement, poste) et vues enregistrees. Le site et la periode restent dans
// l'en-tete. Tous les choix sont dans l'adresse de la page : copier le lien suffit pour partager une vue.
// Une vue enregistree porte un nom construit par le serveur a partir de ses filtres (pas de texte a taper).
import { useState } from "react";
import { errorText } from "@/components/Codes";
import { Icon } from "@/components/Icon";
import { api } from "@/lib/api";

export type FilterValues = { product: string; equipment: string; shift: string };
export const NO_FILTERS: FilterValues = { product: "", equipment: "", shift: "" };

export type FilterOptions = {
  products: { id: string; name: string }[];
  equipment: { id: string; code: string; name: string }[];
  shifts: { code: string; label: string }[];
};

export type SavedView = {
  id: string;
  label: string;
  days: number;
  site: string | null;
  product: string | null;
  equipment: string | null;
  shift: string;
  is_default: boolean;
};

// Etat complet d'un affichage : ce qu'une vue enregistre.
export type ViewState = FilterValues & { days: number; site: string };

export function sameView(v: SavedView, s: ViewState, siteLocked: boolean) {
  return (
    v.days === s.days &&
    (siteLocked || (v.site || "") === s.site) &&
    (v.product || "") === s.product &&
    (v.equipment || "") === s.equipment &&
    (v.shift || "") === s.shift
  );
}

export function viewToState(v: SavedView): ViewState {
  return { days: v.days, site: v.site || "", product: v.product || "", equipment: v.equipment || "", shift: v.shift || "" };
}

// Parametres d'API (et d'adresse) des filtres non vides.
export function filterParams(f: FilterValues): Record<string, string> {
  const out: Record<string, string> = {};
  if (f.product) out.product = f.product;
  if (f.equipment) out.equipment = f.equipment;
  if (f.shift) out.shift = f.shift;
  return out;
}

export function DashboardFilters({
  options,
  values,
  onChange,
  views,
  current,
  siteLocked,
  onViews,
  onApply,
}: {
  options: FilterOptions;
  values: FilterValues;
  onChange: (v: FilterValues) => void;
  views: SavedView[];
  current: ViewState;
  siteLocked: boolean;
  onViews: (v: SavedView[]) => void;
  onApply: (v: SavedView) => void;
}) {
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const active = views.find((v) => sameView(v, current, siteLocked)) || null;
  const anyFilter = Boolean(values.product || values.equipment || values.shift);

  async function run(action: () => Promise<string>) {
    setError(null);
    setMessage(null);
    try {
      const text = await action();
      onViews(await api<SavedView[]>("dashboard/views/"));
      setMessage(text);
    } catch (e) {
      setError(errorText(e));
    }
  }

  const save = () =>
    run(async () => {
      const body = { days: current.days, site: siteLocked ? null : current.site || null, ...filterParams(values) };
      const v = await api<SavedView>("dashboard/views/", { method: "POST", body: JSON.stringify(body) });
      return `Vue « ${v.label} » enregistrée.`;
    });
  const toggleDefault = (v: SavedView) =>
    run(async () => {
      await api(`dashboard/views/${v.id}/default/`, { method: v.is_default ? "DELETE" : "POST" });
      return v.is_default ? "Plus de vue par défaut : le tableau de bord s'ouvre sans filtre." : `Le tableau de bord s'ouvrira sur « ${v.label} ».`;
    });
  const remove = (v: SavedView) =>
    run(async () => {
      await api(`dashboard/views/${v.id}/`, { method: "DELETE" });
      return `Vue « ${v.label} » supprimée.`;
    });
  const copy = () => {
    setError(null);
    navigator.clipboard
      .writeText(window.location.href)
      .then(() => setMessage("Lien copié : il ouvre le tableau de bord avec ces filtres."))
      .catch(() => setError("Copie impossible dans ce navigateur : copiez l'adresse de la page."));
  };

  return (
    <section className="dash-filters" aria-label="Filtres et vues">
      <div className="dash-filter-row">
        <label>
          <span className="muted">Produit</span>
          <select value={values.product} onChange={(e) => onChange({ ...values, product: e.target.value })}>
            <option value="">Tous les produits</option>
            {options.products.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          <span className="muted">Équipement</span>
          <select value={values.equipment} onChange={(e) => onChange({ ...values, equipment: e.target.value })}>
            <option value="">Tous les équipements</option>
            {options.equipment.map((e) => (
              <option key={e.id} value={e.id}>
                {e.code} {e.name}
              </option>
            ))}
          </select>
        </label>
        {options.shifts.length > 0 && (
          <label>
            <span className="muted">Poste</span>
            <select value={values.shift} onChange={(e) => onChange({ ...values, shift: e.target.value })}>
              <option value="">Tous les postes</option>
              {options.shifts.map((s) => (
                <option key={s.code} value={s.code}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
        )}
        {anyFilter && (
          <button type="button" onClick={() => onChange(NO_FILTERS)}>
            <Icon name="x" size={16} />
            Retirer les filtres
          </button>
        )}
      </div>
      <div className="dash-filter-row">
        <label>
          <span className="muted">Vues enregistrées</span>
          <select
            value={active?.id || ""}
            onChange={(e) => {
              const v = views.find((x) => x.id === e.target.value);
              if (v) onApply(v);
            }}
            disabled={!views.length}
          >
            <option value="">{views.length ? (active ? "" : "Choisir une vue") : "Aucune vue enregistrée"}</option>
            {views.map((v) => (
              <option key={v.id} value={v.id}>
                {v.is_default ? `${v.label} (par défaut)` : v.label}
              </option>
            ))}
          </select>
        </label>
        {active ? (
          <>
            <label className="check-inline">
              <input type="checkbox" checked={active.is_default} onChange={() => toggleDefault(active)} />
              Ouvrir le tableau de bord sur cette vue
            </label>
            <button type="button" onClick={() => remove(active)}>
              <Icon name="x" size={16} />
              Supprimer la vue
            </button>
          </>
        ) : (
          <button type="button" onClick={save}>
            <Icon name="plus" size={16} />
            Enregistrer cette vue
          </button>
        )}
        <button type="button" onClick={copy}>
          <Icon name="arrow-left-right" size={16} />
          Copier le lien
        </button>
      </div>
      {message && (
        <p className="notice" role="status">
          {message}
        </p>
      )}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
