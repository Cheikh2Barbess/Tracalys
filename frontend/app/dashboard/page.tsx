"use client";

// Tableau de bord : ecran ouvert par defaut a la connexion. Chaque role a le sien (le serveur choisit les tuiles).
// Une tuile = un indicateur calcule a partir des saisies reelles, avec son etat vert, jaune ou rouge selon les
// seuils de l'entreprise (valeurs par defaut signalees). Un clic agrandit la tuile en plein ecran avec ses
// courbes, ses barres (goulot par etape) et le detail.
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useSession } from "@/components/AppShell";
import { Detail, DetailView, round, Sparkline } from "@/components/Charts";
import { errorText } from "@/components/Codes";
import { Icon, IconName } from "@/components/Icon";
import { DashboardFilters, FilterOptions, FilterValues, NO_FILTERS, SavedView, filterParams, viewToState } from "@/components/DashboardFilters";
import { FictiveBadge, Status, StatusBadge, STATUS_META } from "@/components/Status";
import { SiteFilter, SiteRef, initialSite, storeSite, withSite } from "@/components/SiteFilter";
import { api, ApiError, download } from "@/lib/api";
import { Threshold, thresholdText } from "@/lib/thresholds";

type Tile = {
  code: string;
  title: string;
  value: number | null;
  value_label: string | null;
  unit: string;
  status: Status;
  status_label: string;
  subtitle: string;
  no_compare?: boolean;
  // Groupe C montre avec des chiffres inventes (option Admin) : badge « Fictif », jamais exporte.
  fictive?: boolean;
  threshold: Threshold | null;
  detail: Detail[];
  empty: boolean;
  // period : sur la periode choisie (avec comparaison a la periode d'avant). now : etat actuel.
  // compare : comparaisons jour, semaine, mois, saison dans le plein ecran.
  scope: "period" | "now" | "compare";
  source: string;
  // Meme indicateur sur la periode juste avant (meme duree). null : pas de donnee, ou etat actuel sans historique.
  previous: number | null;
  // Ecran qui explique la tuile (ex. l'ecart a la cible : produit, equipement, arret).
  link: { href: string; label: string } | null;
  // Derniere saisie qui nourrit la tuile : les chiffres sont-ils frais ?
  last_entry: { at: string; by: string | null; what: string } | null;
};
type Dashboard = {
  role: string;
  days: number;
  periods: number[];
  generated_at: string;
  tiles: Tile[];
  site: SiteRef | null;
  sites: SiteRef[];
  site_locked: boolean;
  filters: {
    product: { id: string; name: string } | null;
    equipment: { id: string; code: string; name: string } | null;
    shift: { code: string; label: string } | null;
  };
  filter_options: FilterOptions;
  hidden_tiles: { code: string; title: string }[];
};

const PERIOD_LABELS: Record<number, string> = { 7: "7 derniers jours", 30: "30 derniers jours", 90: "3 derniers mois", 365: "12 derniers mois" };
const PREVIOUS_LABELS: Record<number, string> = { 7: "7 jours d'avant", 30: "30 jours d'avant", 90: "3 mois d'avant", 365: "12 mois d'avant" };
const ROLE_TITLES: Record<string, string> = {
  admin: "Vue direction",
  lecture: "Vue direction (lecture)",
  production: "Vue production",
  qualite: "Vue qualité",
  operateur: "Vue opérateur",
};

// Une icone par indicateur (meme famille que le menu).
const TILE_ICONS: Record<string, IconName> = {
  shifts: "clock",
  handover: "calendar-clock",
  alerts: "bell-ring",
  actions: "list-checks",
  coverage: "package",
  stock_levels: "chevrons-up-down",
  fefo: "calendar-clock",
  mttr: "wrench",
  suppliers: "users",
  data_quality: "file-check",
  targets: "target",
  products: "chart-column",
  line_stops: "circle-pause",
  received: "truck",
  produced: "factory",
  shipped: "ship",
  yields: "scale",
  qc: "clipboard-check",
  moisture: "droplets",
  blocked: "lock",
  approvals: "stamp",
  bottleneck: "hourglass",
  wip: "layers",
  stock: "boxes",
  expiry: "calendar-clock",
  organic: "leaf",
  reception_conformity: "file-check",
  late_entries: "clock",
  runs: "activity",
  my_entries: "list-checks",
  ready_without_qc: "flask-conical",
  fx_oee: "activity",
  fx_micro_stops: "circle-pause",
  fx_process: "droplets",
  fx_energy: "factory",
  fx_orders: "list-checks",
  fx_otif: "ship",
  fx_maintenance: "wrench",
  fx_costs: "scale",
  fx_forecast: "trending-up",
};

function TileValue({ tile }: { tile: Tile }) {
  if (tile.empty || tile.value === null) return <div className="tile-value empty">{(!tile.empty && tile.value_label) || "Pas encore de donnée"}</div>;
  return (
    <div className="tile-value">
      {round(tile.value)} <small>{tile.unit}</small>
      {tile.value_label && (
        <>
          {" "}
          <small>{tile.value_label}</small>
        </>
      )}
    </div>
  );
}

// Evolution par rapport a la periode d'avant. En pourcentage d'ecart, sauf pour un indicateur deja en %
// (ecart en points). Vert si l'evolution va dans le bon sens selon le seuil, rouge sinon, gris sans seuil.
// Toujours un mot (« en hausse », « en baisse », « stable ») en plus de la fleche.
function Trend({ tile, days }: { tile: Tile; days: number }) {
  if (tile.scope !== "period" || tile.no_compare) return null;
  if (tile.empty || tile.value === null) return null;
  const versus = PREVIOUS_LABELS[days] || "période d'avant";
  if (tile.previous === null || tile.previous === undefined) return <span className="trend">Pas de donnée sur les {versus}</span>;
  const points = tile.unit === "%";
  const diff = tile.value - tile.previous;
  if (!points && tile.previous === 0) return <span className="trend">Rien sur la période d&apos;avant</span>;
  const change = points ? diff : (diff * 100) / Math.abs(tile.previous);
  const stable = Math.abs(change) < (points ? 0.1 : 0.5);
  const up = change > 0;
  const better = tile.threshold ? (tile.threshold.direction === "higher" ? up : !up) : null;
  const tone = stable || better === null ? "neutral" : better ? "good" : "bad";
  const word = stable ? "stable" : up ? "en hausse" : "en baisse";
  // Ecart en % arrondi a l'unite, ecart en points a une decimale.
  const size = points ? round(Math.abs(change)) : Math.round(Math.abs(change)).toLocaleString("fr-FR");
  const amount = `${up ? "+" : "-"}${size} ${points ? "pt" : "%"}`;
  return (
    <span className="trend" title={`${word}, période d'avant : ${round(tile.previous)} ${tile.unit}`}>
      <span className={`trend-delta trend-${tone}`}>
        <Icon name={stable ? "move-right" : up ? "trending-up" : "trending-down"} size={14} />
        {stable ? "stable" : amount}
        {!stable && <span className="sr-only">{word}</span>}
      </span>
      <span>vs {versus}</span>
    </span>
  );
}

// Fraicheur : « il y a 5 min », « il y a 3 h », « il y a 2 j ». Plus de 2 jours sans saisie : signale.
function ago(iso: string): string {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (minutes < 60) return `il y a ${minutes} min`;
  if (minutes < 48 * 60) return `il y a ${Math.round(minutes / 60)} h`;
  return `il y a ${Math.round(minutes / 1440)} j`;
}
const stale = (iso: string) => Date.now() - new Date(iso).getTime() > 48 * 3600 * 1000;

function Freshness({ entry }: { entry: Tile["last_entry"] }) {
  if (!entry) return <span className="tile-fresh">Aucune saisie</span>;
  return (
    <span className={stale(entry.at) ? "tile-fresh tile-fresh-old" : "tile-fresh"} title={`${entry.what}, le ${new Date(entry.at).toLocaleString("fr-FR")}${entry.by ? `, par ${entry.by}` : ""}`}>
      <Icon name="clock" size={13} />
      Saisie {ago(entry.at)}
    </span>
  );
}

function TileCard({ tile, days, onOpen }: { tile: Tile; days: number; onOpen: () => void }) {
  const firstLine = tile.detail.find((d) => d.kind === "line");
  return (
    <button
      type="button"
      className={tile.fictive ? "tile tile-fictive" : "tile"}
      onClick={onOpen}
      aria-label={`${tile.title}${tile.fictive ? " (chiffres fictifs)" : ""} : ${tile.status_label}. Ouvrir en plein écran`}
    >
      <span className="tile-head">
        <span className="tile-icon">
          <Icon name={TILE_ICONS[tile.code] || "activity"} size={17} />
        </span>
        <span className="tile-badges">
          {tile.fictive && <FictiveBadge />}
          <StatusBadge status={tile.status} text={tile.status_label} />
        </span>
      </span>
      <span className="tile-title">{tile.title}</span>
      <TileValue tile={tile} />
      <Trend tile={tile} days={days} />
      {firstLine && firstLine.kind === "line" ? (
        <Sparkline series={firstLine.series} aggregate={firstLine.aggregate} />
      ) : (
        tile.subtitle && <span className="tile-sub">{tile.subtitle}</span>
      )}
      <span className="tile-foot">
        <span>{tile.scope === "compare" ? "Jour, semaine, mois, saison" : tile.scope === "now" ? (tile.code === "targets" ? "Mois en cours, à date" : "État actuel, sans comparaison") : PERIOD_LABELS[days] || `${days} jours`}</span>
        <Freshness entry={tile.last_entry} />
      </span>
    </button>
  );
}

function FullScreen({
  tile,
  days,
  site,
  filters,
  onClose,
  canExport,
}: {
  tile: Tile;
  days: number;
  site: string;
  filters: FilterValues;
  onClose: () => void;
  canExport: boolean;
}) {
  const [exportError, setExportError] = useState<string | null>(null);
  const hasTable = !tile.fictive && tile.detail.some((d) => d.kind === "table" || d.kind === "tabs");
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    close.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, [onClose]);
  return (
    <div className="overlay" role="dialog" aria-modal="true" aria-labelledby="tile-full-title">
      <div className="overlay-inner">
        <div className="overlay-head">
          <span className="tile-icon">
            <Icon name={TILE_ICONS[tile.code] || "activity"} size={18} />
          </span>
          <h2 id="tile-full-title">{tile.title}</h2>
          {tile.fictive && <FictiveBadge />}
          <StatusBadge status={tile.status} text={tile.status_label} />
          <button ref={close} type="button" className="overlay-close" onClick={onClose}>
            <Icon name="x" size={16} />
            Fermer (Échap)
          </button>
        </div>
        {tile.fictive && (
          <p className="notice fictive-note" role="note">
            <Icon name="info" size={16} />
            Chiffres fictifs : cet indicateur montre ce que Tracalys calculera plus tard. Les noms sont les vôtres, les chiffres sont
            inventés. Il n&apos;entre ni dans le rapport du mois ni dans les exports.
          </p>
        )}
        <section className="card overlay-summary">
          <TileValue tile={tile} />
          <div style={{ marginTop: 8 }}>
            <Trend tile={tile} days={days} />
          </div>
          {tile.subtitle && <p style={{ margin: "12px 0 0", color: "var(--text-2)" }}>{tile.subtitle}</p>}
          <p className="overlay-meta">
            {tile.scope === "compare" ? "Comparaisons fixes, indépendantes de la période choisie." : tile.scope === "now" ? "État actuel." : `Période : ${PERIOD_LABELS[days] || `${days} jours`}.`} Source : {tile.source}
            <br />
            {tile.last_entry
              ? `Dernière saisie : ${tile.last_entry.what.toLowerCase()} le ${new Date(tile.last_entry.at).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" })}${tile.last_entry.by ? `, par ${tile.last_entry.by}` : ""}.`
              : "Aucune saisie ne nourrit encore cet indicateur."}
            {tile.threshold && (
              <>
                <br />
                Couleur : {thresholdText(tile.threshold)}.
              </>
            )}
          </p>
          {(tile.link || (canExport && hasTable)) && (
            <p style={{ margin: "12px 0 0", display: "flex", flexWrap: "wrap", gap: 8 }}>
              {tile.link && (
                <Link href={tile.link.href} className="btn-link">
                  <Icon name="search" size={16} />
                  {tile.link.label}
                </Link>
              )}
              {canExport && hasTable && (
                <button
                  type="button"
                  onClick={() =>
                    download("dashboard/export/", { kind: "tile", tile: tile.code, days, site: site || null, ...filterParams(filters) }, `tracalys-${tile.code}.csv`)
                      .then(() => setExportError(null))
                      .catch((e) => setExportError(errorText(e)))
                  }
                >
                  <Icon name="download" size={16} />
                  Exporter les tableaux (CSV)
                </button>
              )}
            </p>
          )}
          {exportError && <p role="alert">{exportError}</p>}
        </section>
        {tile.empty ? (
          <p className="muted">Aucune saisie sur la période : rien n&apos;est calculé tant qu&apos;il n&apos;y a pas de donnée.</p>
        ) : (
          <div className="overlay-details">
            {tile.detail.map((d, i) => (
              <DetailView key={i} detail={d} />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export default function DashboardPage() {
  return (
    <Suspense fallback={<p>Chargement...</p>}>
      <DashboardScreen />
    </Suspense>
  );
}

function DashboardScreen() {
  const { me } = useSession();
  const params = useSearchParams();
  const [data, setData] = useState<Dashboard | null>(null);
  const [days, setDays] = useState<number | null>(null);
  const [site, setSite] = useState<string | null>(null);
  const [filters, setFilters] = useState<FilterValues | null>(null);
  const [views, setViews] = useState<SavedView[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Au chargement, et quand un lien change le site dans l'adresse (barre « Kilos séchés par site »).
  const urlSite = params.get("site");
  useEffect(() => {
    setSite(initialSite());
    setOpen(null);
  }, [urlSite]);

  // Filtres de l'adresse (lien partage). Sans aucun choix dans l'adresse : la vue par defaut de l'utilisateur.
  useEffect(() => {
    if (!me) return;
    const url = new URLSearchParams(window.location.search);
    const fromUrl = { product: url.get("product") || "", equipment: url.get("equipment") || "", shift: url.get("shift") || "" };
    const urlDays = Number(url.get("days")) || null;
    api<SavedView[]>("dashboard/views/")
      .then((list) => {
        setViews(list);
        const preset = list.find((v) => v.is_default);
        const chosen = ["site", "days", "product", "equipment", "shift"].some((k) => url.has(k));
        if (!chosen && preset) {
          const v = viewToState(preset);
          if (!me.site) {
            storeSite(v.site);
            setSite(v.site);
          }
          setDays(v.days);
          setFilters({ product: v.product, equipment: v.equipment, shift: v.shift });
          return;
        }
        setDays(urlDays);
        setFilters(fromUrl);
      })
      .catch(() => {
        setDays(urlDays);
        setFilters(fromUrl);
      });
  }, [me]);

  // L'adresse suit les choix : copier le lien suffit pour partager la vue.
  useEffect(() => {
    if (filters === null || site === null || !data) return;
    const q = new URLSearchParams({ ...(site ? { site } : {}), days: String(data.days), ...filterParams(filters) });
    const next = `/dashboard?${q.toString()}`;
    if (window.location.pathname + window.location.search !== next) window.history.replaceState(null, "", next);
  }, [filters, site, data]);

  const load = useCallback(() => {
    if (site === null || filters === null) return;
    const q = new URLSearchParams({ ...(days ? { days: String(days) } : {}), ...filterParams(filters) }).toString();
    api<Dashboard>(withSite(`dashboard/${q ? `?${q}` : ""}`, site))
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => {
        // Site, produit ou equipement oublie (supprime, ou plus le droit) : on retire le filtre.
        if (e instanceof ApiError && e.status === 404 && (site || filters.product || filters.equipment)) {
          storeSite("");
          setSite("");
          setFilters(NO_FILTERS);
          return;
        }
        // Poste desactive depuis l'enregistrement de la vue : on retire ce filtre.
        if (e instanceof ApiError && e.status === 400 && filters.shift) {
          setFilters({ ...filters, shift: "" });
          return;
        }
        setError(errorText(e));
      });
  }, [days, site, filters]);
  useEffect(() => {
    if (me) load();
  }, [me, load]);

  const onClose = useCallback(() => setOpen(null), []);
  if (!me) return null;
  const tile = data?.tiles.find((t) => t.code === open);
  // Les tuiles fictives ne comptent pas dans le resume des couleurs : leurs etats sont inventes.
  const fictive = (data?.tiles || []).filter((t) => t.fictive).length;
  const counts = (data?.tiles || []).filter((t) => !t.fictive).reduce((acc, t) => ({ ...acc, [t.status]: (acc[t.status] || 0) + 1 }), {} as Record<string, number>);
  return (
    <main>
      <div className="dash-head">
        <h1>Tableau de bord</h1>
        <span className="dash-role">{ROLE_TITLES[me.role] || me.role}</span>
        <div className="dash-tools">
          {data && (
            <SiteFilter sites={data.sites} value={data.site?.id || ""} locked={data.site_locked} onChange={setSite} />
          )}
          {data && (
            <label style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
              <span className="muted">Période</span>
              <select value={data.days} onChange={(e) => setDays(Number(e.target.value))}>
                {data.periods.map((p) => (
                  <option key={p} value={p}>
                    {PERIOD_LABELS[p] || `${p} jours`}
                  </option>
                ))}
              </select>
            </label>
          )}
          <button type="button" onClick={load}>
            <Icon name="refresh-cw" size={16} />
            Actualiser
          </button>
          {me.role !== "operateur" && (
            <Link href="/dashboard/rapport" className="btn-link">
              <Icon name="printer" size={16} />
              Rapport du mois
            </Link>
          )}
          <Link href="/dashboard/ecran" className="btn-link">
            <Icon name="monitor" size={16} />
            Grand écran
          </Link>
          {me.role === "admin" && (
            <Link href="/dashboard/cibles" className="btn-link">
              <Icon name="target" size={16} />
              Cibles de production
            </Link>
          )}
          <Link href="/dashboard/stocks" className="btn-link">
            <Icon name="boxes" size={16} />
            Seuils de stock
          </Link>
          {me.role === "admin" && (
            <Link href="/dashboard/seuils" className="btn-link">
              <Icon name="sliders-horizontal" size={16} />
              Régler les seuils
            </Link>
          )}
        </div>
      </div>
      {data && filters && (
        <DashboardFilters
          options={data.filter_options}
          values={filters}
          onChange={setFilters}
          views={views}
          current={{ ...filters, days: data.days, site: data.site?.id || "" }}
          siteLocked={data.site_locked}
          onViews={setViews}
          onApply={(v) => {
            const s = viewToState(v);
            if (!data.site_locked) {
              storeSite(s.site);
              setSite(s.site);
            }
            setDays(s.days);
            setFilters({ product: s.product, equipment: s.equipment, shift: s.shift });
          }}
        />
      )}
      {error && <p role="alert">{error}</p>}
      {data && data.hidden_tiles.length > 0 && (
        <details className="notice notice-neutral dash-hidden">
          <summary>
            {data.hidden_tiles.length} indicateur{data.hidden_tiles.length > 1 ? "s masqués : ils ne se filtrent" : " masqué : il ne se filtre"} pas par{" "}
            {[data.filters.product && "produit", data.filters.equipment && "équipement", data.filters.shift && "poste"].filter(Boolean).join(" ni par ")}{" "}
            (voir la liste)
          </summary>
          <p style={{ margin: "8px 0 0" }}>{data.hidden_tiles.map((t) => t.title).join(", ")}.</p>
        </details>
      )}
      {data && (
        <div className="dash-summary">
          {(["bad", "warn", "ok", "info"] as Status[])
            .filter((s) => counts[s])
            .map((s) => (
              <StatusBadge key={s} status={s} text={`${counts[s]} ${STATUS_META[s].label.toLowerCase()}`} />
            ))}
          {fictive > 0 && (
            <span className="tile-badges">
              <FictiveBadge />
              <small className="muted">{fictive} indicateurs en chiffres fictifs, hors résumé</small>
            </span>
          )}
          <small className="muted">Calculé le {new Date(data.generated_at).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" })}</small>
        </div>
      )}
      {!data && !error && <p>Chargement...</p>}
      <div className="dash-grid">
        {data?.tiles.map((t) => (
          <TileCard key={t.code} tile={t} days={data.days} onOpen={() => setOpen(t.code)} />
        ))}
      </div>
      {tile && data && <FullScreen tile={tile} days={data.days} site={data.site?.id || ""} filters={filters || NO_FILTERS} onClose={onClose} canExport={me.role !== "operateur"} />}
    </main>
  );
}
