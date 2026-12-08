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
