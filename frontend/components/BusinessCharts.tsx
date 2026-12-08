"use client";

// Graphiques « business » : Pareto, bullet, boite a moustaches, courbe de Lorenz. SVG maison, aucune bibliotheque.
// Les calculs (cumul, quartiles, Gini) viennent du serveur (dashboard/charts.py) : ici on dessine seulement.
// Memes regles que components/Charts.tsx : une seule couleur mise en avant, le reste en gris, etat = icone + mot.
import { useRouter } from "next/navigation";
import { DataTable, round } from "@/components/Charts";
import { Status, StatusIcon, STATUS_META } from "@/components/Status";

export type ParetoBar = { label: string; value: number; cumul_pct: number | null; href?: string };
export type BulletZone = { from: number; to: number; status: Status };
export type BulletItem = {
  label: string;
  value: number | null;
  status: Status | null;
  target: number | null;
  target_label: string;
  zones: BulletZone[];
  marks: { label: string; value: number }[];
  max: number;
  note: string;
};
export type BoxGroup = {
  label: string;
  n: number;
  min: number;
  q1: number;
  median: number;
  q3: number;
  max: number;
  mean: number;
  outliers: number[];
  low: number | null;
  high: number | null;
};
export type LorenzDetail = {
  kind: "lorenz";
  title: string;
  unit: string;
  points: { x: number; y: number }[];
  gini: number;
  count: number;
  who: string;
  top_count: number;
  top_share: number;
};

const HIGHLIGHT = "#2e6be6";
const GREY = "#d0d5dd";
const AXIS = "#667085";
const GRID = "#eef0f3";
// Fond du bullet en niveaux de gris (le fonce = la zone non OK) : la couleur reste reservee a l'etat de la valeur.
const ZONE_FILL: Record<Status, string> = { bad: "#d0d5dd", warn: "#e4e7ec", ok: "#f2f4f7", info: "#f2f4f7" };

const nf = (n: number | null | undefined, unit = "") => (n === null || n === undefined ? "Aucune donnée" : `${round(n)}${unit ? ` ${unit}` : ""}`);
const cut = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s);

// Pareto ------------------------------------------------------------------------------------------

// Barres triees, ligne du cumul (axe de droite, en %) et ligne des 80 %. Les causes qui font les 80 %
// premiers (les « causes principales ») sont en couleur, les autres en gris.
export function ParetoChart({ bars, unit }: { bars: ParetoBar[]; unit: string }) {
  const router = useRouter();
  if (!bars.length) return <p className="muted">Aucune donnée.</p>;
  const W = 900, H = 320, L = 56, R = 52, T = 20, B = 62;
  // Axe de gauche jusqu'au total : la barre de chaque cause et le cumul en % se lisent sur la meme hauteur.
  const max = bars.reduce((a, b) => a + b.value, 0) || 1;
  const slot = (W - L - R) / bars.length;
  const y = (v: number) => T + (H - T - B) * (1 - v / max);
  const yp = (p: number) => T + (H - T - B) * (1 - p / 100);
  const cx = (i: number) => L + slot * i + slot / 2;
  // Une cause est « principale » tant que le cumul AVANT elle n'a pas atteint 80 %.
  const vital = bars.map((b, i) => i === 0 || (bars[i - 1].cumul_pct ?? 100) < 80);
  const maxChars = Math.max(6, Math.floor(slot / 7));
  return (
    <figure style={{ margin: 0 }}>
      <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`Pareto en ${unit}`} style={{ maxHeight: 360 }}>
        {[0, 25, 50, 75, 100].map((p) => (
          <g key={p}>
            <line x1={L} x2={W - R} y1={yp(p)} y2={yp(p)} stroke={GRID} />
            <text x={W - R + 8} y={yp(p) + 4} fontSize="12" fill={AXIS}>
              {p} %
            </text>
            {(max >= 8 || p % 50 === 0) && (
              <text x={L - 8} y={yp(p) + 4} textAnchor="end" fontSize="12" fill={AXIS}>
                {round((max * p) / 100)}
              </text>
            )}
          </g>
        ))}
        <line x1={L} x2={W - R} y1={yp(80)} y2={yp(80)} stroke={AXIS} strokeDasharray="5 4" />
        <text x={L + 4} y={yp(80) - 6} fontSize="11" fill={AXIS}>
          80 % du total
        </text>
        {bars.map((b, i) => {
          const w = Math.min(70, slot * 0.66);
          return (
            <g key={b.label} style={b.href ? { cursor: "pointer" } : undefined} onClick={b.href ? () => router.push(b.href!) : undefined}>
              <rect x={cx(i) - w / 2} y={y(b.value)} width={w} height={Math.max(1, y(0) - y(b.value))} rx={3} fill={vital[i] ? HIGHLIGHT : GREY}>
                <title>{`${b.label} : ${nf(b.value, unit)}, cumul ${nf(b.cumul_pct, "%")}`}</title>
              </rect>
              <text x={cx(i)} y={y(b.value) - 6} textAnchor="middle" fontSize="12" fontWeight={i === 0 ? 650 : 500} fill="#344054">
                {round(b.value)}
              </text>
              <text x={cx(i)} y={H - B + 18} textAnchor="middle" fontSize="12" fill="#475467">
                {cut(b.label, maxChars)}
              </text>
            </g>
          );
        })}
        <path d={bars.map((b, i) => `${i ? "L" : "M"}${cx(i)},${yp(b.cumul_pct ?? 0)}`).join("")} fill="none" stroke="#344054" strokeWidth={2} />
        {bars.map((b, i) => (
          <circle key={b.label} cx={cx(i)} cy={yp(b.cumul_pct ?? 0)} r={3.5} fill="#fff" stroke="#344054" strokeWidth={2}>
            <title>{`Cumul jusqu'à ${b.label} : ${nf(b.cumul_pct, "%")}`}</title>
          </circle>
        ))}
        <text x={L} y={H - 12} fontSize="11" fill={AXIS}>
          {`Barres : ${unit} par cause (axe de gauche). Ligne : cumul en % (axe de droite). En couleur : les causes qui font les 80 % premiers.`}
        </text>
      </svg>
      <details>
        <summary className="muted">Voir les valeurs en tableau</summary>
        <DataTable columns={["Cause", `Valeur (${unit})`, "Cumul"]} rows={bars.map((b) => [b.label, nf(b.value), nf(b.cumul_pct, "%")])} />
      </details>
    </figure>
  );
}

// Bullet chart ------------------------------------------------------------------------------------

// Une ligne par indicateur : fond = zones du seuil (fonce = non OK), barre = le reel, trait = la cible,
// petits traits = les autres reperes (minimum, securite, maximum). L'etat de la valeur : icone + mot.
export function BulletChart({ items, unit }: { items: BulletItem[]; unit: string }) {
  if (!items.length) return <p className="muted">Aucune donnée.</p>;
  const W = 560, H = 58, P = 4, Y = 16;
  const hasZones = items.some((it) => it.zones.length);
  return (
    <figure style={{ margin: 0 }}>
      <div className="bullets">
        {items.map((it) => {
          const x = (v: number) => P + ((W - 2 * P) * Math.max(0, Math.min(v, it.max))) / (it.max || 1);
          const st = it.status && it.status !== "info" ? it.status : null;
          const barColor = st === "warn" || st === "bad" ? STATUS_META[st].border : HIGHLIGHT;
          return (
            <div key={it.label} className="bullet-row">
              <span className="bullet-label" title={it.label}>
                {it.label}
                {it.note && <small className="muted">{it.note}</small>}
              </span>
              <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`${it.label} : ${nf(it.value, unit)}`} style={{ maxWidth: 720 }}>
                <rect x={P} y={Y} width={W - 2 * P} height={22} fill="#f9fafb" />
                {it.zones.map((z, k) => (
                  <rect key={k} x={x(z.from)} y={Y} width={Math.max(0, x(z.to) - x(z.from))} height={22} fill={ZONE_FILL[z.status]}>
                    <title>{`Zone ${STATUS_META[z.status].label} : ${nf(z.from)} à ${nf(z.to, unit)}`}</title>
                  </rect>
                ))}
                {it.value !== null && <rect x={P} y={Y + 6} width={Math.max(2, x(it.value) - P)} height={10} rx={2} fill={barColor} />}
                {(() => {
                  // Reperes et cible : etiquette dessous, ou dessus si elle toucherait la precedente.
                  const labels = [...it.marks.map((m) => ({ ...m, strong: false })), ...(it.target !== null ? [{ label: it.target_label, value: it.target, strong: true }] : [])].sort((a, b) => a.value - b.value);
                  let last = -Infinity, up = false;
                  return labels.map((m) => {
                    const at = x(m.value);
                    up = at - last < 90 ? !up : false;
                    last = at;
                    return (
                      <g key={m.label}>
                        <line x1={at} x2={at} y1={Y - (m.strong ? 4 : 2)} y2={Y + 24} stroke={m.strong ? "#101828" : AXIS} strokeWidth={m.strong ? 3 : 1.5} />
                        <text x={at} y={up ? Y - 6 : H - 4} textAnchor="middle" fontSize="10" fill={m.strong ? "#344054" : AXIS}>
                          {`${m.label} ${round(m.value)}`}
                        </text>
                      </g>
                    );
                  });
                })()}
              </svg>
              <span className="bar-value">
                {st && <StatusIcon status={st} />}
                {nf(it.value, unit)}
                {st && <span className="muted"> {STATUS_META[st].label}</span>}
              </span>
            </div>
          );
        })}
      </div>
      {hasZones && (
        <p className="timeline-legend">
          {(["bad", "warn", "ok"] as Status[]).map((s) => (
            <span key={s}>
              <span className="legend-swatch" style={{ background: ZONE_FILL[s], outline: "1px solid #d0d5dd" }} />
              {`Fond : zone ${STATUS_META[s].label}`}
            </span>
          ))}
          <span>
            <span className="legend-swatch" style={{ background: HIGHLIGHT }} />
            Barre : le réel
          </span>
        </p>
      )}
    </figure>
  );
}

// Boite a moustaches ------------------------------------------------------------------------------

function ticks3(min: number, max: number) {
  if (max <= min) return [min];
  return [min, (min + max) / 2, max];
}

// Une ligne par groupe : moustaches (min et max hors valeurs isolees), boite (quart a trois quarts des valeurs),
// trait = mediane, points = valeurs isolees. Zone bleue pale : la specification (fourchette), trait rouge : limite haute seule.
export function BoxPlot({ groups, unit, sharedScale }: { groups: BoxGroup[]; unit: string; sharedScale: boolean }) {
  if (!groups.length) return <p className="muted">Aucune mesure.</p>;
  const W = 640, H = 58, P = 14;
  const span = (g: BoxGroup) => {
    const vals = [g.min, g.max, ...g.outliers, g.low, g.high].filter((v): v is number => v !== null);
    let lo = Math.min(...vals), hi = Math.max(...vals);
    if (hi === lo) {
      lo -= Math.abs(lo) * 0.1 || 1;
      hi += Math.abs(hi) * 0.1 || 1;
    }
    const pad = (hi - lo) * 0.08;
    return [lo - pad, hi + pad] as const;
  };
  const all = groups.map(span);
  const shared = [Math.min(...all.map((s) => s[0])), Math.max(...all.map((s) => s[1]))] as const;
  return (
    <figure style={{ margin: 0 }}>
      <div className="bullets">
        {groups.map((g, gi) => {
          const [lo, hi] = sharedScale ? shared : all[gi];
          const x = (v: number) => P + ((W - 2 * P) * (v - lo)) / (hi - lo || 1);
          const outside = (v: number) => (g.low !== null && v < g.low) || (g.high !== null && v > g.high);
          return (
            <div key={g.label} className="bullet-row">
              <span className="bullet-label" title={g.label}>
                {g.label}
                <small className="muted">{`${g.n} mesure(s)`}</small>
              </span>
              <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`${g.label} : médiane ${nf(g.median, unit)}`} style={{ maxWidth: 820 }}>
                {g.low !== null && g.high !== null && (
                  <rect x={x(g.low)} y={4} width={Math.max(1, x(g.high) - x(g.low))} height={34} fill={HIGHLIGHT} opacity={0.08}>
                    <title>{`Spécification : ${nf(g.low)} à ${nf(g.high, unit)}`}</title>
                  </rect>
                )}
                {g.low === null && g.high !== null && (
                  <line x1={x(g.high)} x2={x(g.high)} y1={2} y2={40} stroke={STATUS_META.bad.border} strokeDasharray="4 3" strokeWidth={2}>
                    <title>{`Limite : ${nf(g.high, unit)}`}</title>
                  </line>
                )}
                <line x1={x(g.min)} x2={x(g.max)} y1={21} y2={21} stroke={AXIS} strokeWidth={1.5} />
                <line x1={x(g.min)} x2={x(g.min)} y1={14} y2={28} stroke={AXIS} strokeWidth={1.5} />
                <line x1={x(g.max)} x2={x(g.max)} y1={14} y2={28} stroke={AXIS} strokeWidth={1.5} />
                <rect x={x(g.q1)} y={10} width={Math.max(2, x(g.q3) - x(g.q1))} height={22} rx={3} fill="#dbe6fc" stroke={HIGHLIGHT} strokeWidth={1.5}>
                  <title>{`${g.label} : la moitié des valeurs entre ${nf(g.q1)} et ${nf(g.q3, unit)}, médiane ${nf(g.median, unit)}, moyenne ${nf(g.mean, unit)}`}</title>
                </rect>
                <line x1={x(g.median)} x2={x(g.median)} y1={8} y2={34} stroke={HIGHLIGHT} strokeWidth={3} />
                {g.outliers.map((v, k) => (
                  <circle key={k} cx={x(v)} cy={21} r={4} fill="#fff" stroke={outside(v) ? STATUS_META.bad.border : AXIS} strokeWidth={2}>
                    <title>{`Valeur isolée : ${nf(v, unit)}`}</title>
                  </circle>
                ))}
                {ticks3(lo, hi).map((t) => (
                  <text key={t} x={x(t)} y={H - 4} textAnchor="middle" fontSize="10" fill={AXIS}>
                    {round(t)}
                  </text>
                ))}
              </svg>
              <span className="bar-value">{`Médiane ${nf(g.median, unit)}`}</span>
            </div>
          );
        })}
      </div>
      <p className="timeline-legend">
        <span>Boîte : la moitié centrale des valeurs. Trait épais : la médiane. Moustaches : le reste, hors valeurs isolées (points).</span>
        {!sharedScale && <span>Chaque ligne a sa propre échelle.</span>}
      </p>
      <details>
        <summary className="muted">Voir les valeurs en tableau</summary>
        <DataTable
          columns={["Groupe", "Mesures", "Minimum", "1er quartile", "Médiane", "3e quartile", "Maximum", "Moyenne", "Valeurs isolées", "Spécification"]}
          rows={groups.map((g) => [
            g.label,
            g.n,
            nf(g.min, unit),
            nf(g.q1, unit),
            nf(g.median, unit),
            nf(g.q3, unit),
            nf(g.max, unit),
            nf(g.mean, unit),
            g.outliers.length ? g.outliers.map((v) => round(v)).join(", ") : "Aucune",
            g.low !== null && g.high !== null ? `${nf(g.low)} à ${nf(g.high, unit)}` : g.high !== null ? `Au plus ${nf(g.high, unit)}` : "Aucune",
          ])}
        />
      </details>
    </figure>
  );
}

// Courbe de Lorenz ------------------------------------------------------------------------------

// Diagonale = tous les fournisseurs livrent autant. Plus la courbe s'en ecarte, plus les apports dependent de peu de fournisseurs.
export function LorenzChart({ detail }: { detail: LorenzDetail }) {
  const W = 520, H = 360, L = 48, R = 16, T = 14, B = 44;
  const x = (v: number) => L + ((W - L - R) * v) / 100;
  const y = (v: number) => T + (H - T - B) * (1 - v / 100);
  const curve = detail.points.map((p, i) => `${i ? "L" : "M"}${x(p.x)},${y(p.y)}`).join("");
  const mark = 100 - (detail.top_count * 100) / detail.count;
  const markY = 100 - detail.top_share;
  return (
    <figure style={{ margin: 0 }} className="lorenz">
      <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Courbe de Lorenz" style={{ maxWidth: 560 }}>
        {[0, 25, 50, 75, 100].map((t) => (
          <g key={t}>
            <line x1={x(0)} x2={x(100)} y1={y(t)} y2={y(t)} stroke={GRID} />
            <text x={L - 8} y={y(t) + 4} textAnchor="end" fontSize="12" fill={AXIS}>{`${t} %`}</text>
            <text x={x(t)} y={H - B + 18} textAnchor="middle" fontSize="12" fill={AXIS}>{`${t} %`}</text>
          </g>
        ))}
        <path d={`${curve}L${x(0)},${y(0)}Z`} fill={HIGHLIGHT} opacity={0.08} />
        <line x1={x(0)} y1={y(0)} x2={x(100)} y2={y(100)} stroke={AXIS} strokeDasharray="6 5" />
        <text x={x(52)} y={y(58)} fontSize="11" fill={AXIS} transform={`rotate(-34 ${x(52)} ${y(58)})`}>
          Égalité parfaite
        </text>
        <path d={curve} fill="none" stroke={HIGHLIGHT} strokeWidth={2.5} strokeLinejoin="round" />
        <line x1={x(mark)} x2={x(mark)} y1={y(markY)} y2={y(0)} stroke={HIGHLIGHT} strokeDasharray="3 3" />
        <circle cx={x(mark)} cy={y(markY)} r={4} fill={HIGHLIGHT} stroke="#fff" strokeWidth={2}>
          <title>{`Les ${detail.top_count} plus gros ${detail.who} livrent ${nf(detail.top_share, "%")} des ${detail.unit}`}</title>
        </circle>
        <text x={x(0)} y={H - 6} fontSize="11" fill={AXIS}>{`Part cumulée des ${detail.who}, du plus petit au plus gros`}</text>
      </svg>
      <p className="timeline-legend">
        <span>{`Axe vertical : part cumulée des ${detail.unit} reçus.`}</span>
        <span>{`Indice de Gini : ${round(detail.gini)} (0 = tous livrent autant, proche de 1 = un seul livre presque tout).`}</span>
      </p>
    </figure>
  );
}

// Sankey -----------------------------------------------------------------------------------------------

export type SankeyDetail = {
  kind: "sankey";
  title: string;
  unit: string;
  note: string;
  nodes: { name: string; column: number; in: number; out: number; value: number }[];
  links: { source: string; target: string; value: number }[];
};

const LOSS = /^Pertes/;

// Colonnes = etapes dans l'ordre du flux. Epaisseur d'une bande = kilos. Pertes en gris, flux utiles en bleu.
export function SankeyChart({ detail }: { detail: SankeyDetail }) {
  const columns = Math.max(...detail.nodes.map((n) => n.column)) + 1;
  // Au moins 150 px par colonne : au-dela de 6 etapes, le graphique defile a l'horizontale.
  const W = Math.max(960, columns * 150 + 120), T = 16, B = 16, NW = 14, GAP = 22, LABEL = 170;
  const byCol: SankeyDetail["nodes"][] = Array.from({ length: columns }, () => []);
  detail.nodes.forEach((n) => byCol[n.column].push(n));
  // Dans une colonne : les plus gros en haut, les pertes toujours en bas.
  byCol.forEach((col) => col.sort((a, b) => (LOSS.test(a.name) ? 1 : 0) - (LOSS.test(b.name) ? 1 : 0) || b.value - a.value));
  const tallest = Math.max(...byCol.map((col) => col.reduce((a, n) => a + n.value, 0)));
  const maxNodes = Math.max(...byCol.map((c) => c.length));
  const H = Math.max(340, 80 * maxNodes + T + B);
  const chars = Math.max(10, Math.floor(((W - LABEL - 20) / Math.max(1, columns - 1) - NW - 12) / 6.6));
  const k = (H - T - B - GAP * (maxNodes - 1)) / (tallest || 1);
  const colX = (c: number) => (columns === 1 ? W / 2 : 10 + (c * (W - LABEL - 20 - NW)) / (columns - 1));
  const pos: Record<string, { x: number; y: number; h: number; inOff: number; outOff: number }> = {};
  byCol.forEach((col, c) => {
    let y = T;
    col.forEach((n) => {
      const h = Math.max(2, n.value * k);
      pos[n.name] = { x: colX(c), y, h, inOff: 0, outOff: 0 };
      y += h + GAP;
    });
  });
  const ordered = [...detail.links].sort((a, b) => pos[a.target].y - pos[b.target].y);
  return (
    <figure style={{ margin: 0 }}>
      <div className="chart-scroll">
      <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width={W > 1100 ? W : "100%"} role="img" aria-label={detail.title}>
        {ordered.map((lk, i) => {
          const s = pos[lk.source], t = pos[lk.target];
          const th = Math.max(1, lk.value * k);
          const y0 = s.y + s.outOff, y1 = t.y + t.inOff;
          s.outOff += th;
          t.inOff += th;
          const x0 = s.x + NW, x1 = t.x, mid = (x0 + x1) / 2;
          const d = `M${x0},${y0}C${mid},${y0} ${mid},${y1} ${x1},${y1}L${x1},${y1 + th}C${mid},${y1 + th} ${mid},${y0 + th} ${x0},${y0 + th}Z`;
          return (
            <path key={i} d={d} fill={LOSS.test(lk.target) ? "#98a2b3" : HIGHLIGHT} opacity={LOSS.test(lk.target) ? 0.35 : 0.22}>
              <title>{`${lk.source} vers ${lk.target} : ${nf(lk.value, detail.unit)}`}</title>
            </path>
          );
        })}
        {detail.nodes.map((n) => {
          const p = pos[n.name];
          const last = n.column === columns - 1 && columns > 1;
          return (
            <g key={n.name}>
              <rect x={p.x} y={p.y} width={NW} height={p.h} rx={2} fill={LOSS.test(n.name) ? "#667085" : "#1d4ed8"}>
                <title>{`${n.name} : entrée ${nf(n.in, detail.unit)}, sortie ${nf(n.out, detail.unit)}`}</title>
              </rect>
              <text x={p.x + NW + 5} y={p.y + Math.min(p.h / 2, 30) - 2} fontSize="12" fontWeight={600} fill="#344054" className="halo">
                {cut(n.name, last ? 30 : chars)}
              </text>
              <text x={p.x + NW + 5} y={p.y + Math.min(p.h / 2, 30) + 12} fontSize="11" fill={AXIS} className="halo">
                {nf(n.value, detail.unit)}
              </text>
            </g>
          );
        })}
      </svg>
      </div>
      {detail.note && <p className="timeline-legend"><span>{detail.note}</span></p>}
      <details>
        <summary className="muted">Voir les flux en tableau</summary>
        <DataTable columns={["De", "Vers", `Quantité (${detail.unit})`]} rows={detail.links.map((l) => [l.source, l.target, nf(l.value)])} />
      </details>
    </figure>
  );
}

// Entonnoir --------------------------------------------------------------------------------------------

export type FunnelDetail = {
  kind: "funnel";
  title: string;
  unit: string;
  note: string;
  stages: { label: string; value: number; pct_first: number | null; pct_prev: number | null; note: string }[];
};

export function FunnelChart({ detail }: { detail: FunnelDetail }) {
  const W = 900, rowH = 52, T = 6, C = 430, MAXW = 520;
  const H = T + detail.stages.length * rowH + 4;
  const first = detail.stages[0]?.value || 1;
  const w = (v: number) => Math.max(24, (MAXW * v) / first);
  return (
    <figure style={{ margin: 0 }}>
      <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={detail.title} style={{ maxHeight: 340 }}>
        {detail.stages.map((s, i) => {
          const y = T + i * rowH, top = w(s.value), next = detail.stages[i + 1] ? w(detail.stages[i + 1].value) : top;
          const d = `M${C - top / 2},${y}L${C + top / 2},${y}L${C + next / 2},${y + rowH - 6}L${C - next / 2},${y + rowH - 6}Z`;
          return (
            <g key={s.label}>
              <path d={d} fill={i === detail.stages.length - 1 ? HIGHLIGHT : i === 0 ? "#c7d7fb" : "#dbe6fc"} />
              <text x={C} y={y + rowH / 2} textAnchor="middle" fontSize="15" fontWeight={650} fill={i === detail.stages.length - 1 ? "#fff" : "#101828"}>
                {round(s.value)}
              </text>
              <text x={20} y={y + rowH / 2 + 2} fontSize="13" fill="#344054">
                {s.label}
              </text>
              <text x={W - 10} y={y + rowH / 2 + 2} textAnchor="end" fontSize="12" fill={AXIS}>
                {i === 0 ? "Départ" : `${nf(s.pct_first, "%")} du départ, ${nf(s.pct_prev, "%")} de l'étape d'avant`}
              </text>
            </g>
          );
        })}
      </svg>
      {detail.note && <p className="timeline-legend"><span>{detail.note}</span></p>}
    </figure>
  );
}

// Cartographie du flux de valeur (VSM) -------------------------------------------------------------------

export type VsmDetail = {
  kind: "vsm";
  title: string;
  note: string;
  lead_h: number;
  process_h: number;
  wait_h: number;
  va_pct: number | null;
  steps: { label: string; process_h: number | null; wait_h: number | null; runs: number; stock_kg: number | null; status: Status }[];
};

// Triangle = stock qui attend avant l'etape (attente moyenne), boite = l'etape (duree moyenne). En bas, l'echelle
// des temps : attentes en haut, transformation en bas, et le delai total.
export function VsmChart({ detail }: { detail: VsmDetail }) {
  const n = detail.steps.length;
  if (!n) return <p className="muted">Aucune donnée.</p>;
  // 200 px par etape, a taille reelle : au-dela de 5 etapes, le graphique defile a l'horizontale.
  const slot = 200, W = Math.max(960, n * slot), H = 230, boxW = 128, triX = (i: number) => slot * i + 28;
  const boxX = (i: number) => slot * i + 62;
  const ladderY = 196;
  return (
    <figure style={{ margin: 0 }}>
      <div className="chart-scroll">
      <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width={W} role="img" aria-label={detail.title}>
        <defs>
          <marker id="vsm-arrow" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
            <path d="M0,0L8,4L0,8Z" fill={AXIS} />
          </marker>
        </defs>
        {detail.steps.map((s, i) => {
          const st = s.status === "warn" || s.status === "bad" ? s.status : null;
          const tx = triX(i), bx = boxX(i);
          return (
            <g key={s.label}>
              {/* Triangle d'attente (symbole « stock » de la VSM). */}
              <path d={`M${tx},${44}L${tx + 22},${82}L${tx - 22},${82}Z`} fill={st ? STATUS_META[st].bg : "#f2f4f7"} stroke={st ? STATUS_META[st].border : AXIS} strokeWidth={1.5} />
              <text x={tx} y={76} textAnchor="middle" fontSize="12" fontWeight={700} fill={st ? STATUS_META[st].fg : "#344054"}>
                I
              </text>
              <text x={tx} y={100} textAnchor="middle" fontSize="12" fill="#344054">
                {s.wait_h === null ? "Attente ?" : `${round(s.wait_h)} h`}
              </text>
              {st && (
                <text x={tx} y={116} textAnchor="middle" fontSize="10" fill={STATUS_META[st].fg}>
                  {STATUS_META[st].label}
                </text>
              )}
              <line x1={tx + 26} x2={bx - 4} y1={63} y2={63} stroke={AXIS} markerEnd="url(#vsm-arrow)" />
              <rect x={bx} y={26} width={boxW} height={96} rx={8} fill="#fff" stroke="#1d4ed8" strokeWidth={1.5} />
              <rect x={bx} y={26} width={boxW} height={26} rx={8} fill="#dbe6fc" />
              <text x={bx + boxW / 2} y={44} textAnchor="middle" fontSize="12" fontWeight={650} fill="#1d4ed8">
                {cut(s.label, 17)}
                <title>{s.label}</title>
              </text>
              <text x={bx + 8} y={70} fontSize="11" fill="#344054">{`Durée : ${s.process_h === null ? "?" : `${round(s.process_h)} h`}`}</text>
              <text x={bx + 8} y={88} fontSize="11" fill="#344054">{`${s.runs} déclaration(s)`}</text>
              <text x={bx + 8} y={106} fontSize="11" fill={AXIS}>{`Sortie : ${s.stock_kg ? nf(s.stock_kg, "kg") : "0 kg"} en stock`}</text>
              {i < n - 1 && <line x1={bx + boxW + 2} x2={triX(i + 1) - 26} y1={63} y2={63} stroke={AXIS} markerEnd="url(#vsm-arrow)" />}
              {/* Echelle des temps : attente en haut, duree en bas. */}
              <path d={`M${slot * i + 4},${ladderY - 18}H${boxX(i) - 4}V${ladderY + 4}H${boxX(i) + boxW}V${ladderY - 18}`} fill="none" stroke={AXIS} />
              <text x={(slot * i + boxX(i)) / 2} y={ladderY - 24} textAnchor="middle" fontSize="11" fill="#344054">
                {s.wait_h === null ? "" : `${round(s.wait_h)} h`}
              </text>
              <text x={boxX(i) + boxW / 2} y={ladderY + 18} textAnchor="middle" fontSize="11" fill="#1d4ed8">
                {s.process_h === null ? "" : `${round(s.process_h)} h`}
              </text>
            </g>
          );
        })}
      </svg>
      </div>
      <p className="timeline-legend">
        <span>{`Délai total ${nf(detail.lead_h, "h")} : ${nf(detail.wait_h, "h")} d'attente (marches du haut), ${nf(detail.process_h, "h")} de transformation (marches du bas)${detail.va_pct !== null ? `, soit ${nf(detail.va_pct, "%")} du délai` : ""}.`}</span>
        {detail.note && <span>{detail.note}</span>}
      </p>
    </figure>
  );
}

// Radar ------------------------------------------------------------------------------------------------

export type RadarDetail = { kind: "radar"; title: string; unit: string; note: string; axes: string[]; series: { name: string; values: (number | null)[] }[] };

const RADAR_COLORS = [HIGHLIGHT, "#475467", "#98a2b3", "#b4bcc8"];

export function RadarChart({ detail }: { detail: RadarDetail }) {
  const W = 620, H = 420, cx = W / 2, cy = 210, R = 150, n = detail.axes.length;
  const pt = (i: number, v: number) => {
    const a = -Math.PI / 2 + (2 * Math.PI * i) / n;
    return [cx + (R * v * Math.cos(a)) / 100, cy + (R * v * Math.sin(a)) / 100];
  };
  return (
    <figure style={{ margin: 0 }}>
      <svg className="chart-svg" viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={detail.title} style={{ maxWidth: 680 }}>
        {[25, 50, 75, 100].map((r) => (
          <g key={r}>
            <polygon points={detail.axes.map((_, i) => pt(i, r).join(",")).join(" ")} fill="none" stroke={GRID} />
            <text x={cx + 4} y={cy - (R * r) / 100 + 12} fontSize="10" fill={AXIS}>{`${r} %`}</text>
          </g>
        ))}
        {detail.axes.map((label, i) => {
          const [x, y] = pt(i, 100), [lx, ly] = pt(i, 116);
          return (
            <g key={label}>
              <line x1={cx} y1={cy} x2={x} y2={y} stroke={GRID} />
              <text x={lx} y={ly + 4} textAnchor={Math.abs(lx - cx) < 10 ? "middle" : lx > cx ? "start" : "end"} fontSize="12" fill="#344054">
                {label}
              </text>
            </g>
          );
        })}
        {detail.series.map((s, si) => {
          const pts = s.values.map((v, i) => (v === null ? null : pt(i, v))).filter((p): p is number[] => p !== null);
          const color = RADAR_COLORS[si % RADAR_COLORS.length];
          return (
            <g key={s.name}>
              <polygon points={pts.map((p) => p.join(",")).join(" ")} fill={color} fillOpacity={si === 0 ? 0.12 : 0.05} stroke={color} strokeWidth={si === 0 ? 2.5 : 1.75} strokeDasharray={si === 0 ? undefined : "6 4"} />
              {s.values.map((v, i) =>
                v === null ? null : (
                  <circle key={i} cx={pt(i, v)[0]} cy={pt(i, v)[1]} r={3.5} fill={color}>
                    <title>{`${s.name}, ${detail.axes[i]} : ${nf(v, "%")}`}</title>
                  </circle>
                ),
              )}
            </g>
          );
        })}
      </svg>
      <p className="timeline-legend">
        {detail.series.map((s, si) => (
          <span key={s.name}>
            <span className="legend-swatch" style={{ background: RADAR_COLORS[si % RADAR_COLORS.length] }} />
            {s.name}
          </span>
        ))}
        {detail.note && <span>{detail.note}</span>}
      </p>
      <details>
        <summary className="muted">Voir les valeurs en tableau</summary>
        <DataTable columns={["Indicateur", ...detail.series.map((s) => s.name)]} rows={detail.axes.map((a, i) => [a, ...detail.series.map((s) => nf(s.values[i], "%"))])} />
      </details>
    </figure>
  );
}
