"use client";

// Fiche de traçabilite par lot pour le client, a imprimer en PDF (bouton Imprimer du navigateur, « Enregistrer en
// PDF »). Une page par lot expedie : produit, statut bio, date limite, controle qualite, etapes, origine.
// Le nom des producteurs n'apparait que si on coche la case (donnee commerciale de l'entreprise).
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useState } from "react";
import { ORGANIC, day, errorText, withUnit } from "@/components/Codes";
import { api } from "@/lib/api";

type Origin = {
  lot_code: string;
  article_name: string;
  organic_status: string;
  received_on: string | null;
  variety: string | null;
  harvest_date: string | null;
  parcel_code: string | null;
  parcel_locality: string | null;
  producer?: string | null;
};
type LotSheet = {
  lot_code: string;
  article_code: string;
  article_name: string;
  base_unit: string;
  quantity: string;
  organic_status: string;
  date_type: string;
  expiry_date: string | null;
  production_date: string | null;
  quality: { lot_code: string; checked_on: string; moisture_pct: string | null; aw: string | null; ph: string | null; criteria: string[] } | null;
  steps: { step: string; ended_on: string; equipment: string | null; lot_code: string }[];
  origins: Origin[];
  summary: { producers: number; parcels: number; varieties: string[]; harvest_from: string | null; harvest_to: string | null };
};
type Sheet = {
  company_name: string;
  with_producers: boolean;
  shipment: {
    shipped_on: string;
    customer_name: string;
    customer_city: string;
    container_number: string;
    seal_number: string;
    export_document_ref: string;
    bill_of_lading: string;
    site_name: string | null;
  };
  lots: LotSheet[];
};

const cell = { border: "1px solid #ccc", padding: "4px 6px", textAlign: "left" as const, verticalAlign: "top" as const };
const frDay = (d: string | null) => (d ? day(d) : "");

function LotPage({ sheet, lot, index }: { sheet: Sheet; lot: LotSheet; index: number }) {
  const s = sheet.shipment;
  return (
    <section className="report-section" style={{ breakAfter: index < sheet.lots.length - 1 ? "page" : "auto", marginBottom: 32 }}>
      <h2 style={{ marginBottom: 4 }}>
        Fiche de traçabilité du lot {lot.lot_code}
      </h2>
      <p style={{ margin: "0 0 12px" }}>
        {sheet.company_name}
        {s.site_name ? `, ${s.site_name}` : ""}. Expédition du {frDay(s.shipped_on)} pour {s.customer_name}
        {s.customer_city ? ` (${s.customer_city})` : ""}.
      </p>
      <table style={{ borderCollapse: "collapse", width: "100%", marginBottom: 12 }}>
        <tbody>
          <tr>
            <th style={cell}>Produit</th>
            <td style={cell}>
              {lot.article_code} {lot.article_name}
            </td>
            <th style={cell}>Quantité expédiée</th>
            <td style={cell}>{withUnit(lot.quantity, lot.base_unit)}</td>
          </tr>
          <tr>
            <th style={cell}>Statut bio</th>
            <td style={cell}>{ORGANIC[lot.organic_status] || "Sans objet"}</td>
            <th style={cell}>{lot.date_type === "dlc" ? "DLC" : "DDM"}</th>
            <td style={cell}>{frDay(lot.expiry_date)}</td>
          </tr>
          <tr>
            <th style={cell}>Date de fabrication</th>
            <td style={cell}>{frDay(lot.production_date)}</td>
            <th style={cell}>Conteneur et plomb</th>
            <td style={cell}>
              {s.container_number || "Non renseigné"}
              {s.seal_number ? `, plomb ${s.seal_number}` : ""}
            </td>
          </tr>
          <tr>
            <th style={cell}>Certificat d&apos;inspection (COI)</th>
            <td style={cell}>{s.export_document_ref || "Non renseigné"}</td>
            <th style={cell}>Connaissement (BL)</th>
            <td style={cell}>{s.bill_of_lading || "Non renseigné"}</td>
          </tr>
        </tbody>
      </table>

      <h3>Contrôle qualité</h3>
      {lot.quality ? (
        <p>
          Conforme le {frDay(lot.quality.checked_on)}
          {lot.quality.lot_code !== lot.lot_code ? ` (contrôle du lot ${lot.quality.lot_code} dont il est issu)` : ""}.
          {lot.quality.moisture_pct ? ` Humidité ${lot.quality.moisture_pct.replace(".", ",")} %.` : ""}
          {lot.quality.aw ? ` aw ${lot.quality.aw.replace(".", ",")}.` : ""}
          {lot.quality.ph ? ` pH ${lot.quality.ph.replace(".", ",")}.` : ""}
        </p>
      ) : (
        <p>Aucun contrôle conforme enregistré sur ce lot ou ses lots d&apos;origine.</p>
      )}

      <h3>Étapes de fabrication</h3>
      {lot.steps.length === 0 ? (
        <p>Aucune étape déclarée.</p>
      ) : (
        <table style={{ borderCollapse: "collapse", width: "100%", marginBottom: 12 }}>
          <thead>
            <tr>
              <th style={cell}>Date</th>
              <th style={cell}>Étape</th>
              <th style={cell}>Équipement</th>
              <th style={cell}>Lot obtenu</th>
            </tr>
          </thead>
          <tbody>
            {lot.steps.map((st, i) => (
              <tr key={i}>
                <td style={cell}>{frDay(st.ended_on)}</td>
                <td style={cell}>{st.step}</td>
                <td style={cell}>{st.equipment || ""}</td>
                <td style={cell}>{st.lot_code}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      <h3>Origine de la matière</h3>
      <p>
        {lot.summary.producers} producteur{lot.summary.producers > 1 ? "s" : ""}
        {lot.summary.parcels ? `, ${lot.summary.parcels} parcelle${lot.summary.parcels > 1 ? "s" : ""}` : ""}
        {lot.summary.varieties.length ? `, variété${lot.summary.varieties.length > 1 ? "s" : ""} ${lot.summary.varieties.join(", ")}` : ""}
        {lot.summary.harvest_from
          ? lot.summary.harvest_from === lot.summary.harvest_to
            ? `, récolte du ${frDay(lot.summary.harvest_from)}`
            : `, récolte du ${frDay(lot.summary.harvest_from)} au ${frDay(lot.summary.harvest_to)}`
          : ""}
        .
      </p>
      <table style={{ borderCollapse: "collapse", width: "100%" }}>
        <thead>
          <tr>
            <th style={cell}>Lot reçu</th>
            <th style={cell}>Réception</th>
            <th style={cell}>Variété</th>
            <th style={cell}>Récolte</th>
            <th style={cell}>Parcelle</th>
            <th style={cell}>Statut bio</th>
            {sheet.with_producers && <th style={cell}>Producteur</th>}
          </tr>
        </thead>
        <tbody>
          {lot.origins.map((o) => (
            <tr key={o.lot_code}>
              <td style={cell}>
                {o.lot_code}
                <br />
                <small>{o.article_name}</small>
              </td>
              <td style={cell}>{frDay(o.received_on)}</td>
              <td style={cell}>{o.variety || ""}</td>
              <td style={cell}>{frDay(o.harvest_date)}</td>
              <td style={cell}>
                {o.parcel_code || ""}
                {o.parcel_locality ? ` (${o.parcel_locality})` : ""}
              </td>
              <td style={cell}>{ORGANIC[o.organic_status] || ""}</td>
              {sheet.with_producers && <td style={cell}>{o.producer || ""}</td>}
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

function SheetView() {
  const params = useSearchParams();
  const id = params.get("id") || "";
  const [producers, setProducers] = useState(false);
  const [sheet, setSheet] = useState<Sheet | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!id) return;
    setError(null);
    api<Sheet>(`shipments/${id}/trace-sheet/${producers ? "?producers=1" : ""}`)
      .then(setSheet)
      .catch((e) => setError(errorText(e)));
  }, [id, producers]);
  if (!id) return <p role="alert">Choisissez une expédition dans l&apos;écran Expéditions.</p>;
  return (
    <>
      <div className="no-print" style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center", marginBottom: 16 }}>
        <a href="/expeditions">Retour aux expéditions</a>
        <label>
          <input type="checkbox" checked={producers} onChange={(e) => setProducers(e.target.checked)} /> Afficher le nom des producteurs
        </label>
        <button type="button" onClick={() => window.print()}>
          Imprimer ou enregistrer en PDF
        </button>
        {sheet && <span style={{ color: "var(--muted)" }}>{sheet.lots.length} lot(s), une page par lot.</span>}
      </div>
      {error && <p role="alert">{error}</p>}
      {sheet && sheet.lots.map((lot, i) => <LotPage key={lot.lot_code} sheet={sheet} lot={lot} index={i} />)}
    </>
  );
}

export default function TraceSheetPage() {
  return (
    <main className="report">
      <Suspense fallback={<p>Chargement...</p>}>
        <SheetView />
      </Suspense>
    </main>
  );
}
