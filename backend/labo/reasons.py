"""Listes codees des analyses de laboratoire (regle du projet : pas de texte libre, sauf precision de « Autre »)."""

from lots.reasons import LAB_BLOCK, OTHER

# Analyses demandees par lot. Pesticides et aflatoxines : demandees par le pilote (questionnaire du 05/12/2026).
ANALYSES = {
    "pesticides": "Résidus de pesticides",
    "aflatoxines": "Aflatoxines",
    "ochratoxine": "Ochratoxine A",
    "microbiologie": "Microbiologie (salmonelles, E. coli, levures et moisissures)",
    "metaux_lourds": "Métaux lourds",
    "sulfites": "Sulfites (SO2)",
    OTHER: "Autre (préciser)",
}

__all__ = ["ANALYSES", "LAB_BLOCK"]
