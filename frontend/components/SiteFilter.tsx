"use client";

// Filtre de site (usine) des ecrans du tableau de bord. Le choix est garde dans le navigateur, pour passer d'un
// ecran a l'autre (tableau de bord, ecart, rapport, grand ecran, cibles) sans le refaire.
// Un utilisateur rattache a un site n'a pas de choix : l'API impose son site, l'ecran l'affiche.
import { Icon } from "@/components/Icon";

const KEY = "tracalys.site";

export type SiteRef = { id: string; name: string };

export function storedSite(): string {
  try {
    return window.localStorage.getItem(KEY) || "";
  } catch {
    return "";
  }
}

export function storeSite(id: string) {
  try {
    if (id) window.localStorage.setItem(KEY, id);
    else window.localStorage.removeItem(KEY);
  } catch {
    // Stockage indisponible (navigation privee) : le filtre vaut pour cet ecran seulement.
  }
}

// Site demande dans l'adresse (?site=...), sinon celui garde dans le navigateur.
export function initialSite(): string {
  if (typeof window === "undefined") return "";
  const fromUrl = new URLSearchParams(window.location.search).get("site");
  if (fromUrl !== null) {
    storeSite(fromUrl);
    return fromUrl;
  }
  return storedSite();
}

// Ajoute le parametre site a une adresse d'API (rien si toute l'entreprise).
export function withSite(path: string, site: string): string {
  if (!site) return path;
  return `${path}${path.includes("?") ? "&" : "?"}site=${encodeURIComponent(site)}`;
}

export function SiteFilter({
  sites,
  value,
  locked,
  onChange,
}: {
  sites: SiteRef[];
  value: string;
  locked: boolean;
  onChange: (id: string) => void;
}) {
  if (locked && sites.length) {
    return (
      <span className="site-chip" title="Votre compte est rattaché à ce site">
        <Icon name="factory" size={16} />
        {sites[0].name}
      </span>
    );
  }
  if (sites.length < 2) return null;
  return (
    <label style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
      <span className="muted">Site</span>
      <select
        value={value}
        onChange={(e) => {
          storeSite(e.target.value);
          onChange(e.target.value);
        }}
      >
        <option value="">Tous les sites</option>
        {sites.map((s) => (
          <option key={s.id} value={s.id}>
            {s.name}
          </option>
        ))}
      </select>
    </label>
  );
}
