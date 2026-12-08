"""Motifs codes (listes fermees). Regle du proprietaire, 26/11/2026 : le moins de texte libre possible.

Un commentaire libre n'est exige que pour le motif « autre ». Le code est stocke, le libelle est affiche.
"""

from rest_framework.exceptions import ValidationError

OTHER = "autre"

BLOCK = {
    "contamination": "Contamination ou corps étranger",
    "emballage_abime": "Emballage abîmé",
    "etiquetage_non_conforme": "Étiquetage non conforme",
    "date_depassee": "DLC ou DDM dépassée",
    "temperature": "Température non respectée",
    "analyse_non_conforme": "Analyse non conforme",
    "suspicion_allergene": "Suspicion d'allergène",
    "reclamation_client": "Réclamation client",
    OTHER: "Autre (préciser)",
}
# Reception non conforme : meme liste que le blocage, le lot nait bloque.
RECEPTION = BLOCK
RECEPTION_PREFIX = "Réception non conforme"
# Code des lots bloques a reception avant les motifs codes de reception (26/11/2026), garde pour l'affichage.
RECEPTION_NON_CONFORME = "reception_non_conforme"
# Lot produit par une declaration annulee : bloque automatiquement, jamais reutilisable.
RUN_CANCELLED = "declaration_annulee"
BLOCK_AUTO = {RECEPTION_NON_CONFORME: "Réception non conforme", RUN_CANCELLED: "Déclaration de production annulée"}

# Annulation d'un mouvement (contre-mouvement).
REVERSAL = {
    "erreur_saisie": "Erreur de saisie",
    "mauvais_lot": "Mauvais lot",
    "mauvaise_quantite": "Mauvaise quantité",
    "mauvais_type": "Mauvais type de mouvement",
    "mauvais_partenaire": "Mauvais client ou fournisseur",
    "doublon": "Saisie en double",
    OTHER: "Autre (préciser)",
}

APPROVAL = {
    "release": {
        "analyse_conforme": "Analyse refaite conforme",
        "controle_conforme": "Nouveau contrôle conforme",
        "cause_corrigee": "Cause du blocage corrigée (tri, réétiquetage)",
        "blocage_erreur": "Blocage fait par erreur",
        OTHER: "Autre (préciser)",
    },
    "destroy": {
        "contamination": "Contamination ou corps étranger",
        "date_depassee": "DLC ou DDM dépassée",
        "analyse_non_conforme": "Analyse non conforme",
        "allergene_non_declare": "Allergène non déclaré",
        "retour_client": "Retour client non réutilisable",
        "decision_autorite": "Décision des autorités",
        OTHER: "Autre (préciser)",
    },
    "scrap": {
        "casse": "Casse ou chute",
        "emballage_abime": "Emballage abîmé",
        "produit_non_conforme": "Produit non conforme",
        "date_depassee": "DLC ou DDM dépassée",
        "perte_manutention": "Perte de manutention ou déversement",
        "echantillon": "Échantillon ou analyse",
        OTHER: "Autre (préciser)",
    },
    "adjust": {
        "ecart_inventaire": "Écart constaté à l'inventaire",
        "erreur_saisie": "Erreur de saisie",
        "erreur_unite": "Erreur d'unité ou de conversion",
        OTHER: "Autre (préciser)",
    },
}

REJECT = {
    "justification_insuffisante": "Justification insuffisante",
    "quantite_incorrecte": "Quantité incorrecte",
    "mauvais_lot": "Mauvais lot",
    "verification_en_cours": "Vérification encore en cours",
    "action_inutile": "Action inutile",
    OTHER: "Autre (préciser)",
}

# Saisie faite apres coup. Proposition du 27/11/2026 : tolerance de 2 heures entre le geste et la saisie.
LATE_ENTRY = {
    "ressaisie_papier": "Ressaisie d'une fiche papier",
    "tablette_indisponible": "Tablette ou réseau indisponible",
    "oubli": "Oubli de saisie",
    "correction_controle": "Correction après un contrôle",
    OTHER: "Autre (préciser)",
}

# Controle qualite du produit (liste fermee de criteres, chacun conforme ou non conforme).
QUALITY_CRITERIA = {
    "humidite": "Humidité dans la spécification",
    "aspect_couleur": "Aspect et couleur",
    "odeur_gout": "Odeur et goût",
    "corps_etrangers": "Absence de corps étrangers",
    "nuisibles": "Absence d'insectes ou de moisissures",
    "poids_net": "Poids net du colis",
    "etiquetage": "Étiquetage du colis (lot, statut bio)",
    # Option « Contrôles aw, pH et dureté » (ecran Pipeline).
    "aw": "Activité de l'eau (aw) dans la spécification",
    "ph": "pH dans la spécification",
    "durete": "Dureté (texture)",
}
QUALITY_OPTION_CRITERIA = ("aw", "ph", "durete")
QUALITY_BLOCK = "controle_qualite_non_conforme"
BLOCK_AUTO[QUALITY_BLOCK] = "Contrôle qualité non conforme"
# Analyse de laboratoire non conforme (app labo, 08/12/2026).
LAB_BLOCK = "analyse_labo_non_conforme"
BLOCK_AUTO[LAB_BLOCK] = "Analyse de laboratoire non conforme"

ALL_APPROVAL_CODES = sorted({code for codes in APPROVAL.values() for code in codes})


def check(codes, code, comment, field="reason_code"):
    """Retourne (code, commentaire nettoye). Commentaire obligatoire pour « autre »."""
    if code not in codes:
        raise ValidationError({field: ["Choisissez un motif dans la liste."]})
    comment = (comment or "").strip()
    if code == OTHER and not comment:
        raise ValidationError({"comment": ["Précisez le motif « Autre »."]})
    return code, comment


def text(codes, code, comment):
    """Texte lisible : libelle, plus le commentaire s'il y en a un."""
    label = {**codes, **BLOCK_AUTO}.get(code, code)
    if code == OTHER:
        return comment
    return f"{label} : {comment}" if comment else label


def as_options(codes):
    return [{"code": c, "label": label} for c, label in codes.items()]

# Declassement de morceaux non conformes en un autre produit (reponses du pilote, 05/12/2026).
DOWNGRADE = {
    "brisures": "Morceaux cassés ou brisures",
    "calibre": "Taille hors calibre",
    "couleur": "Couleur non conforme",
    "aspect": "Aspect (taches, brûlures)",
    "humidite": "Humidité hors spécification",
    "durete": "Dureté (trop dur ou trop mou)",
    OTHER: "Autre (préciser)",
}
