"use client";

// Grand ecran d'atelier : les indicateurs du role en tres grand, sans menu, rafraichis toutes les minutes.
// Lisible de loin : valeur, etat en mot et en couleur, une ligne d'explication, l'heure de la derniere saisie.
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useSession } from "@/components/AppShell";
import { round } from "@/components/Charts";
import { errorText } from "@/components/Codes";
import { Icon } from "@/components/Icon";
import { Status, StatusBadge } from "@/components/Status";
import { storedSite, withSite } from "@/components/SiteFilter";
import { api } from "@/lib/api";

type Tile = {
  code: string;
  title: string;
  value: number | null;
  value_label: string | null;
  unit: string;
  status: Status;
  status_label: string;
  subtitle: string;
  empty: boolean;
  fictive?: boolean;
  last_entry: { at: string } | null;
};
type Dashboard = { generated_at: string; tiles: Tile[]; site: { id: string; name: string } | null };

const REFRESH_SECONDS = 60;

export default function GrandEcran() {
  const { me } = useSession();
  const [data, setData] = useState<Dashboard | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => new Date());

  const load = useCallback(() => {
    api<Dashboard>(withSite("dashboard/?days=7", storedSite()))
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => {
    if (!me) return;
    load();
    const refresh = setInterval(load, REFRESH_SECONDS * 1000);
    const clock = setInterval(() => setNow(new Date()), 1000);
    return () => {
      clearInterval(refresh);
      clearInterval(clock);
    };
  }, [me, load]);

  if (!me) return null;
  // Le grand ecran de l'atelier ne montre que des chiffres reels : jamais les tuiles fictives.
  const tiles = (data?.tiles || []).filter((t) => !t.empty && !t.fictive);
  return (
    <div className="tv">
      <header className="tv-head">
        <strong>
          {me.tenant_name}
          {data?.site ? ` · ${data.site.name}` : ""}
        </strong>
        <span className="tv-clock">{now.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}</span>
        <span className="muted">
          7 derniers jours · mis à jour à {data ? new Date(data.generated_at).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" }) : "..."}, toutes les minutes
        </span>
        <Link href="/dashboard" className="btn-link">
          <Icon name="x" size={16} />
          Quitter le grand écran
        </Link>
      </header>
      {error && <p role="alert">{error}</p>}
      <div className="tv-grid">
        {tiles.map((t) => (
          <section key={t.code} className={`tv-tile tv-${t.status}`}>
            <span className="tv-title">{t.title}</span>
            <StatusBadge status={t.status} text={t.status_label} />
            <span className="tv-value">
              {t.value === null ? "" : round(t.value)}
              <small>
                {" "}
                {t.unit} {t.value_label || ""}
              </small>
            </span>
            {t.subtitle && <span className="tv-sub">{t.subtitle}</span>}
          </section>
        ))}
      </div>
    </div>
  );
}
