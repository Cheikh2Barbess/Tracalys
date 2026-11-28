"""Postes (equipes) et points de passation : listes fermees.

Postes donnes par le proprietaire le 28/11/2026 : journee normale, poste de jour (Tagesschicht), matin
(Frühschicht), apres-midi (Spätschicht), nuit (Nachtschicht). Chaque entreprise active les siens et regle leurs
heures (ShiftSetting). Les heures ci-dessous sont des valeurs par defaut, a confirmer avec chaque client.
Ne jamais retirer un code : des declarations l'utilisent.
"""

import datetime

from django.utils import timezone

from lots.reasons import OTHER

CATALOG = [
    {"code": "journee", "name": "Journée normale", "start": datetime.time(8), "end": datetime.time(17)},
    {"code": "jour", "name": "Poste de jour", "start": datetime.time(6), "end": datetime.time(18)},
    {"code": "matin", "name": "Matin", "start": datetime.time(6), "end": datetime.time(14)},
    {"code": "apres_midi", "name": "Après-midi", "start": datetime.time(14), "end": datetime.time(22)},
    {"code": "nuit", "name": "Nuit", "start": datetime.time(22), "end": datetime.time(6)},
]
BY_CODE = {s["code"]: s for s in CATALOG}

# Points de passation. « needs » : ce que le point demande en plus (un lot, un equipement, une precision).
POINTS = {
    "rien_a_signaler": {"label": "Rien à signaler", "needs": ""},
    "equipement_a_surveiller": {"label": "Équipement à surveiller", "needs": "equipment"},
    "lot_a_surveiller": {"label": "Lot à surveiller", "needs": "lot"},
    "controle_a_faire": {"label": "Contrôle qualité à faire", "needs": "lot"},
    "sechage_en_cours": {"label": "Séchage en cours à suivre", "needs": "equipment"},
    "matiere_bientot_manquante": {"label": "Matière ou emballage bientôt manquant", "needs": ""},
    "nettoyage_a_faire": {"label": "Nettoyage à faire", "needs": ""},
    "personnel": {"label": "Absence ou manque de personnel", "needs": ""},
    OTHER: {"label": "Autre (préciser)", "needs": "comment"},
}
NOTHING = "rien_a_signaler"


def _hour(t):
    return f"{t.hour} h" if not t.minute else f"{t.hour} h {t.minute:02d}"


def label(code, start, end):
    """« Matin (6 h à 14 h) »."""
    if code not in BY_CODE:
        return code
    return f"{BY_CODE[code]['name']} ({_hour(start)} à {_hour(end)})"


def contains(start, end, t):
    """L'heure t est-elle dans le poste ? Un poste dont la fin precede le debut passe minuit."""
    if start < end:
        return start <= t < end
    return t >= start or t < end


def window(start, end, day):
    """Debut et fin (heure locale) du poste qui commence le jour `day`."""
    begin = timezone.make_aware(datetime.datetime.combine(day, start))
    finish = timezone.make_aware(datetime.datetime.combine(day, end))
    if finish <= begin:
        finish += datetime.timedelta(days=1)
    return begin, finish


def start_day(start, end, moment):
    """Jour ou a commence le poste qui contient `moment` (la veille pour 3 h du matin d'un poste de nuit)."""
    local = timezone.localtime(moment)
    if start > end and local.time() < end:
        return local.date() - datetime.timedelta(days=1)
    return local.date()
