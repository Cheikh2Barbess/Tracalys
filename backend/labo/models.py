"""Analyses de laboratoire par lot : un echantillon envoye, puis son resultat. Tables en INSERTION SEULE.

Reponse du pilote (08/12/2026) : les resultats du labo arrivent AVANT le depart du conteneur. Une option du client
(ecran Pipeline) peut donc refuser une expedition tant que le resultat n'est pas arrive et conforme.

Une erreur ne se corrige pas en modifiant une ligne : on envoie un nouvel echantillon (nouvelle analyse).
"""

from django.conf import settings
from django.db import models

from core.models import TenantModel


class LabSample(TenantModel):
    lot = models.ForeignKey("lots.Lot", on_delete=models.PROTECT, related_name="lab_samples")
    analysis_code = models.CharField("analyse (code)", max_length=40)
    comment = models.TextField("précision (analyse « Autre »)", blank=True)
    laboratory = models.ForeignKey("catalog.ListValue", on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="+")
    sample_ref = models.CharField("n° d'échantillon ou de demande", max_length=60, blank=True)
    sampled_at = models.DateTimeField("date d'envoi")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    late_reason_code = models.CharField("motif de saisie tardive (code)", max_length=40, blank=True)
    late_comment = models.TextField("précision sur la saisie tardive", blank=True)

    class Meta:
        verbose_name = "échantillon envoyé au laboratoire"
        indexes = [models.Index(fields=["tenant", "sampled_at"])]


class LabResult(TenantModel):
    class Result(models.TextChoices):
        CONFORME = "conforme", "Conforme"
        NON_CONFORME = "non_conforme", "Non conforme"

    sample = models.OneToOneField(LabSample, on_delete=models.PROTECT, related_name="result")
    result = models.CharField("résultat", max_length=20, choices=Result.choices)
    report_ref = models.CharField("n° du rapport d'analyse", max_length=60, blank=True)
    comment = models.TextField("précision", blank=True)
    received_at = models.DateTimeField("date de réception du résultat")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, related_name="+")
    late_reason_code = models.CharField("motif de saisie tardive (code)", max_length=40, blank=True)
    late_comment = models.TextField("précision sur la saisie tardive", blank=True)

    class Meta:
        verbose_name = "résultat d'analyse"
