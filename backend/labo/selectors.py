"""Lectures des analyses de laboratoire. La RLS de PostgreSQL filtre par client."""

from django.http import Http404

from core.sites import on_user_site
from labo import reasons
from labo.models import LabResult, LabSample
from lots import reasons as lot_reasons
from lots import selectors as lot_selectors
from lots.models import Lot


def samples(*, user, lot_id=None, pending=None, limit=200):
    qs = LabSample.objects.select_related("lot__article", "lot__site", "laboratory", "user", "result__user")
    qs = on_user_site(qs, user, "lot__site_id")
    if lot_id:
        qs = qs.filter(lot_id=lot_id)
    if pending is True:
        qs = qs.filter(result__isnull=True)
    return list(qs.order_by("-sampled_at", "-created_at")[:limit])


def sample_or_404(*, user, sample_id, full=False):
    base = (LabSample.objects.select_related("lot__article", "lot__site", "laboratory", "user", "result__user")
            if full else LabSample.objects.select_related("lot"))
    qs = on_user_site(base, user, "lot__site_id").filter(pk=sample_id)
    sample = qs.first()
    if sample is None:
        raise Http404
    return sample


def analysis_label(sample):
    return lot_reasons.text(reasons.ANALYSES, sample.analysis_code, sample.comment)


def lab_clearance(lot):
    """Le lot peut-il partir chez un client du point de vue des analyses ? Retourne (ok, explication).

    Les analyses du lot ET de ses lots d'origine comptent (le pilote analyse le lot seche, puis expedie ses cartons).
    Pour chaque lot et chaque analyse, le dernier echantillon envoye decide : resultat attendu = refus, non
    conforme = refus. Sans aucune analyse : refus."""
    ids = [lot.id, *lot_selectors._related_lot_ids([lot.id], "up").keys()]
    found = list(LabSample.objects.filter(lot_id__in=ids).select_related("lot", "result")
                 .order_by("lot_id", "analysis_code", "-sampled_at", "-created_at"))
    if not found:
        return False, (f"Le lot {lot.code} n'a aucune analyse de laboratoire (réglage de votre entreprise : pas "
                       "d'expédition sans résultat conforme).")
    latest = {}
    for s in found:
        latest.setdefault((s.lot_id, s.analysis_code), s)
    for s in latest.values():
        result = getattr(s, "result", None)
        if result is None:
            return False, f"Analyse « {analysis_label(s)} » du lot {s.lot.code} : résultat attendu."
        if result.result == LabResult.Result.NON_CONFORME:
            return False, f"Analyse « {analysis_label(s)} » du lot {s.lot.code} : non conforme."
    return True, ""


def lab_lots(*, user):
    """Lots proposes a l'envoi : du stock, pas d'emballage, pas detruits."""
    qs = lot_selectors.lots().filter(balance__gt=0).exclude(status=Lot.Status.DETRUIT).exclude(
        article__article_type="emballage")
    return list(on_user_site(qs, user).order_by("-production_date", "code")[:300])
