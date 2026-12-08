"use client";

// Mise en page commune : bandeau en haut, menu a gauche, ecran choisi a droite.
// Le menu respecte les droits par role et masque les modules desactives dans l'ecran Pipeline.
// Ce composant ne fait que de l'affichage : chaque ecran garde ses propres controles d'acces,
// et l'API refuse de toute facon ce que le role ne permet pas.
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { ReactNode, createContext, useContext, useEffect, useRef, useState } from "react";
import { Icon, IconName } from "@/components/Icon";
import { api } from "@/lib/api";

export type Me = {
  id: string;
  username: string;
  first_name?: string;
  last_name?: string;
  role: string;
  tenant_name: string;
  // Site de rattachement : la personne ne voit que ce site (sauf tracabilite et rappel). Vide : toute l'entreprise.
  site?: { id: string; name: string } | null;
};

// Nom affiche dans le bandeau : prenom et nom de la fiche, sinon l'identifiant.
function displayName(me: Me) {
  return [me.first_name, me.last_name].map((s) => (s || "").trim()).filter(Boolean).join(" ") || me.username;
}
// Initiales de l'avatar : premiere lettre des deux premiers mots (« Awa Bamba » donne « AB »).
function initials(name: string) {
  return name
    .split(/[\s.]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("");
}

// Pictogramme de la marque : une feuille sur fond vert (Lucide « leaf »), en attendant un vrai logo.
function BrandMark() {
  return (
    <span className="brand-mark" aria-hidden="true">
      <Icon name="leaf" size={18} />
    </span>
  );
}

type Health = { status: string; database: string };
type PipelineBlock = { steps: { code: string; is_active: boolean }[] };

type Session = {
  // undefined = verification en cours, null = pas connecte.
  me: Me | null | undefined;
  setMe: (me: Me | null) => void;
};

const SessionContext = createContext<Session>({ me: undefined, setMe: () => {} });

export function useSession() {
  return useContext(SessionContext);
}

const ROLE_LABELS: Record<string, string> = {
  admin: "Administrateur",
  qualite: "Qualité",
  production: "Production",
  operateur: "Opérateur",
  lecture: "Lecture",
};

type NavItem = { href: string; label: string; hint: string; icon: IconName; roles?: string[]; module?: string };

// L'ordre suit le parcours du produit. Les roles reprennent ceux de l'ancien accueil, sans changement.
// « Tableau de bord » vient en tete : c'est l'ecran ouvert par defaut a la connexion (contenu selon le role).
const NAV: NavItem[] = [
  { href: "/dashboard", icon: "layout-dashboard", label: "Tableau de bord", hint: "Indicateurs de votre rôle, en vert, jaune ou rouge" },
  { href: "/referentiels", icon: "library-big", label: "Référentiels", hint: "Articles, fournisseurs, clients, parcelles, sites et équipements" },
  { href: "/pipeline", icon: "workflow", label: "Pipeline", hint: "Les 8 blocs, du producteur au conteneur" },
  { href: "/tracabilite", icon: "scan-search", label: "Traçabilité", hint: "Recherche amont et aval", roles: ["admin", "qualite", "production", "lecture"] },
  { href: "/receptions", icon: "truck", label: "Réceptions", hint: "Enregistrer une livraison", roles: ["admin", "qualite", "production", "operateur"] },
  { href: "/tri", icon: "sliders-horizontal", label: "Tri à la réception", hint: "Pourris, abîmés, mûrs vers le lavage, pas mûrs vers le mûrissement", roles: ["admin", "qualite", "production", "operateur"], module: "tri_entree" },
  { href: "/production", icon: "factory", label: "Production", hint: "Déclarer une étape (mûrissement, séchage, cartons, palette)", roles: ["admin", "production", "operateur"] },
  { href: "/four", icon: "thermometer", label: "Fiche four", hint: "Chariots, claies, température et humidité", roles: ["admin", "production", "operateur", "qualite", "lecture"], module: "releves_sechoir" },
  { href: "/actions", icon: "list-checks", label: "Actions", hint: "Alertes et actions : qui fait quoi, pour quand" },
  { href: "/arrets", icon: "circle-pause", label: "Arrêts de ligne", hint: "Séchoir ou ligne à l'arrêt : cause, durée, planifié ou non" },
  { href: "/passation", icon: "calendar-clock", label: "Passation", hint: "Consignes d'une équipe à la suivante, avec le résumé du poste" },
  { href: "/transferts", icon: "arrow-left-right", label: "Transferts", hint: "Envoyer un lot vers une autre usine", roles: ["admin", "production", "operateur"], module: "transfert" },
  { href: "/declassement", icon: "layers", label: "Déclassement", hint: "Morceaux non conformes vers un autre produit", roles: ["admin", "qualite", "production", "operateur"], module: "declassement" },
  { href: "/labo", icon: "flask-conical", label: "Analyses labo", hint: "Échantillons envoyés et résultats par lot", roles: ["admin", "qualite", "production", "lecture"], module: "analyses_labo" },
  { href: "/qualite", icon: "clipboard-check", label: "Contrôle qualité", hint: "Contrôle qualité d'un lot", roles: ["admin", "qualite"] },
  { href: "/expeditions", icon: "ship", label: "Expéditions", hint: "Conteneur, plomb, certificat d'inspection", roles: ["admin", "production"], module: "expedition" },
  { href: "/registre", icon: "package", label: "Registre de production", hint: "Lot matière, lot fini, colis et sachets", roles: ["admin", "qualite", "production", "lecture"], module: "registre_production" },
  { href: "/bilan", icon: "scale", label: "Bilan matière", hint: "Rendements et écarts", roles: ["admin", "qualite", "production", "lecture"] },
  { href: "/rappel", icon: "siren", label: "Rappel", hint: "Rapport de rappel depuis un carton, une palette ou un conteneur", roles: ["admin", "qualite", "production", "lecture"] },
  { href: "/dossier-audit", icon: "file-check", label: "Dossier d'audit", hint: "Preuves pour l'inspection bio, à imprimer en PDF", roles: ["admin", "qualite", "production", "lecture"], module: "dossier_audit" },
  { href: "/validations", icon: "stamp", label: "Validations", hint: "Déblocage, destruction, rebut, ajustement", roles: ["admin", "qualite", "production", "operateur"] },
  { href: "/journal", icon: "scroll-text", label: "Journal d'audit", hint: "Qui a fait quoi, et quand", roles: ["admin", "qualite"] },
  { href: "/utilisateurs", icon: "users", label: "Utilisateurs", hint: "Créer, modifier, désactiver", roles: ["admin"] },
];

export default function AppShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [me, setMe] = useState<Me | null | undefined>(undefined);
  const [health, setHealth] = useState<Health | null>(null);
  // Modules facultatifs desactives dans l'ecran Pipeline : leur bouton n'est pas affiche.
  const [off, setOff] = useState<string[]>([]);
  // Hauteur reelle du bandeau : le menu de gauche se fige juste en dessous, meme si le bandeau passe sur deux lignes.
  const topbar = useRef<HTMLElement>(null);
  const [topbarHeight, setTopbarHeight] = useState(0);

  useEffect(() => {
    api<Health>("health/").then(setHealth).catch(() => setHealth({ status: "injoignable", database: "?" }));
    api<Me>("auth/me/").then(setMe).catch(() => setMe(null));
  }, []);

  // Pas (ou plus) connecte sur un autre ecran que l'accueil (session expiree, demo rechargee, lien ouvert sans
  // session) : retour a la page de connexion, au lieu d'un ecran vide.
  useEffect(() => {
    if (me === null && pathname !== "/") router.replace("/");
  }, [me, pathname, router]);

  // Relu a chaque changement d'ecran : un module coche ou decoche dans Pipeline apparait aussitot.
  useEffect(() => {
    if (!me) return;
    api<PipelineBlock[]>("production/pipeline/")
      .then((blocks) => setOff(blocks.flatMap((b) => b.steps).filter((s) => !s.is_active).map((s) => s.code)))
      .catch(() => setOff([]));
  }, [me, pathname]);

  useEffect(() => {
    const el = topbar.current;
    if (!el) return;
    const observer = new ResizeObserver(() => setTopbarHeight(el.offsetHeight));
    observer.observe(el);
    return () => observer.disconnect();
  }, [me]);

  async function onLogout() {
    await api("auth/logout/", { method: "POST" }).catch(() => null);
    setMe(null);
    router.push("/");
  }

  const session = { me, setMe };

  if (!me) {
    // Pas connecte (ou verification en cours) : pas de menu, seulement le nom et l'ecran demande.
    return (
      <SessionContext.Provider value={session}>
        <div className="shell-guest">
          <Link href="/" className="brand brand-guest">
            <BrandMark />
            Tracalys
          </Link>
          <p className="guest-status">
            Service : <strong>{health ? health.status : "..."}</strong>, base de données : <strong>{health ? health.database : "..."}</strong>
          </p>
          {children}
        </div>
      </SessionContext.Provider>
    );
  }

  // Grand ecran d'atelier : ni bandeau ni menu, seulement les indicateurs.
  if (pathname === "/dashboard/ecran") {
    return <SessionContext.Provider value={session}>{children}</SessionContext.Provider>;
  }

  const items = NAV.filter((i) => (!i.roles || i.roles.includes(me.role)) && (!i.module || !off.includes(i.module)));
  const healthy = health?.status === "ok" && health?.database === "ok";

  return (
    <SessionContext.Provider value={session}>
      <div className="shell" style={{ ["--topbar-h" as string]: `${topbarHeight}px` }}>
        <header ref={topbar} className="topbar no-print">
          <Link href="/" className="brand">
            <BrandMark />
            Tracalys
          </Link>
          <span className="company">
            <Icon name="building-2" size={16} />
            {me.tenant_name}
            {me.site && <span className="muted"> · {me.site.name}</span>}
          </span>
          <span className="spacer" />
          <span className="status" title={health ? `Service : ${health.status}, base de données : ${health.database}` : "Vérification..."}>
            <span className={`dot ${health ? (healthy ? "ok" : "ko") : ""}`} />
            {health ? (healthy ? "Service et base OK" : "Service ou base en défaut") : "..."}
          </span>
          <span className="user">
            <span className="avatar" aria-hidden="true">
              {initials(displayName(me))}
            </span>
            <span className="user-text">
              <strong>{displayName(me)}</strong>
              <span className="role">{ROLE_LABELS[me.role] || me.role}</span>
            </span>
          </span>
          <button type="button" className="logout" onClick={onLogout}>
            <Icon name="log-out" size={16} />
            Se déconnecter
          </button>
        </header>
        <nav className="sidebar no-print" aria-label="Menu principal">
          {items.map((i) => {
            const active = pathname === i.href || pathname.startsWith(`${i.href}/`);
            return (
              <Link key={i.href} href={i.href} title={i.hint} className={`navbtn${active ? " active" : ""}`} aria-current={active ? "page" : undefined}>
                <Icon name={i.icon} size={18} />
                {i.label}
              </Link>
            );
          })}
        </nav>
        <div className="content">{children}</div>
      </div>
    </SessionContext.Provider>
  );
}
