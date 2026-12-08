"""Analyses de laboratoire : envoi d'un echantillon, puis son resultat. Toute ecriture passe par ici.

Un resultat non conforme bloque le lot disponible dans la meme transaction (comme un controle qualite).
"""

from django.db import transaction
from rest_framework.exceptions import ValidationError

from audit.services import record_audit
from catalog.models import Article, ListValue
from events.services import publish_event
from labo import reasons
from labo.models import LabResult, LabSample
from lots import reasons as lot_reasons
from lots import services as lots
from lots.models import Lot
from production.pipeline import require_module


def _sample_values(s):
    return {
        "lot_id": str(s.lot_id), "analysis_code": s.analysis_code, "comment": s.comment,
        "laboratory_id": str(s.laboratory_id) if s.laboratory_id else None, "sample_ref": s.sample_ref,
        "sampled_at": s.sampled_at.isoformat(), "late_reason_code": s.late_reason_code,
    }


@transaction.atomic
def send_sample(*, tenant_id, user, lot_id, analysis_code, laboratory=None, sample_ref="", comment="",
                sampled_at=None, late_reason_code="", late_comment=""):
    """Un echantillon du lot part au laboratoire pour une analyse de la liste."""
    require_module("analyses_labo", field="analysis_code")
    analysis_code, comment = lot_reasons.check(reasons.ANALYSES, analysis_code, comment, field="analysis_code")
    if laboratory is not None and (laboratory.list_code != ListValue.List.LABORATOIRE or not laboratory.is_active):
        raise ValidationError({"laboratory": ["Choisissez un laboratoire actif de la liste."]})
    sampled_at, late_reason_code, late_comment = lots.check_entry_time(sampled_at, late_reason_code, late_comment,
                                                                       field="sampled_at")
    lot = lots._lock(lot_id)
    if lot.article.article_type == Article.Type.EMBALLAGE:
        raise ValidationError({"lot": ["Un emballage ne part pas au laboratoire."]})
    if lot.status == Lot.Status.DETRUIT:
        raise ValidationError({"lot": [f"Le lot {lot.code} est détruit."]})
    sample = LabSample.objects.create(
        tenant_id=tenant_id, lot=lot, analysis_code=analysis_code, comment=comment, laboratory=laboratory,
        sample_ref=sample_ref.strip(), sampled_at=sampled_at, user=user, late_reason_code=late_reason_code,
        late_comment=late_comment,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=sample, new_values=_sample_values(sample))
    publish_event(tenant_id=tenant_id, event_type="lab.sample_sent",
                  payload={"sample_id": str(sample.id), "lot_id": str(lot.id), "analysis_code": analysis_code})
    return sample


@transaction.atomic
def record_result(*, tenant_id, user, sample_id, result, report_ref="", comment="", received_at=None,
                  late_reason_code="", late_comment=""):
    """Resultat d'un echantillon (un seul par echantillon). Non conforme : le lot disponible est bloque."""
    require_module("analyses_labo", field="result")
    if result not in LabResult.Result.values:
        raise ValidationError({"result": ["Conforme ou non conforme."]})
    sample = LabSample.objects.select_related("lot").filter(pk=sample_id).first()
    if sample is None:
        raise ValidationError({"sample": ["Échantillon introuvable."]})
    received_at, late_reason_code, late_comment = lots.check_entry_time(received_at, late_reason_code, late_comment,
                                                                        field="received_at")
    if received_at < sample.sampled_at:
        raise ValidationError({"received_at": ["Le résultat ne peut pas arriver avant l'envoi de l'échantillon."]})
    lot = lots._lock(sample.lot_id)
    if LabResult.objects.filter(sample=sample).exists():
        raise ValidationError({"sample": ["Cet échantillon a déjà un résultat. Pour une contre-analyse, envoyez un "
                                          "nouvel échantillon."]})
    comment = (comment or "").strip()
    if result == LabResult.Result.NON_CONFORME and not comment:
        raise ValidationError({"comment": ["Précisez ce qui est non conforme (substance, valeur, limite)."]})
    row = LabResult.objects.create(
        tenant_id=tenant_id, sample=sample, result=result, report_ref=report_ref.strip(), comment=comment,
        received_at=received_at, user=user, late_reason_code=late_reason_code, late_comment=late_comment,
    )
    record_audit(tenant_id=tenant_id, user=user, action="create", entity=row, new_values={
        "sample_id": str(sample.id), "lot_id": str(lot.id), "result": result, "report_ref": row.report_ref,
        "comment": comment, "received_at": received_at.isoformat(), "late_reason_code": late_reason_code,
    })
    publish_event(tenant_id=tenant_id, event_type="lab.result_recorded",
                  payload={"result_id": str(row.id), "lot_id": str(lot.id), "result": result})
    if result == LabResult.Result.NON_CONFORME and lot.status == Lot.Status.DISPONIBLE:
        old = lots._lot_values(lot)
        lot.status, lot.block_code = Lot.Status.BLOQUE, reasons.LAB_BLOCK
        lot.block_reason = f"Analyse de laboratoire non conforme : {reasons.ANALYSES[sample.analysis_code].lower()}"
        lot.save(update_fields=["status", "block_code", "block_reason", "updated_at"])
        record_audit(tenant_id=tenant_id, user=user, action="block", entity=lot, old_values=old,
                     new_values=lots._lot_values(lot))
        publish_event(tenant_id=tenant_id, event_type="lot.blocked",
                      payload={"lot_id": str(lot.id), "reason_code": reasons.LAB_BLOCK})
    return row
