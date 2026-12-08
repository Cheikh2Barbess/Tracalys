"""Analyses de laboratoire par lot, et option « pas d'expedition sans resultat conforme ».

Reponse du pilote (08/12/2026) : les resultats du labo arrivent avant le depart du conteneur."""

import datetime

import pytest
from django.utils import timezone

from audit.models import AuditLog
from catalog import services as catalog
from core.tenancy import tenant_context
from events.models import OutboxEvent
from labo.models import LabResult, LabSample
from production import services as production
from shipping.tests.test_shipments_and_recall import chain, qc_ok, run, ship  # noqa: F401 (fixture)

SAMPLES = "/api/v1/lab/samples/"
OPTIONS = "/api/v1/lab/samples/options/"


def send(client, lot_id, code="pesticides", **extra):
    return client.post(SAMPLES, {"lot": str(lot_id), "analysis_code": code, **extra}, format="json")


def result(client, sample_id, value="conforme", **extra):
    return client.post(f"{SAMPLES}{sample_id}/result/", {"result": value, **extra}, format="json")


def enable(tenant, user, *codes):
    with tenant_context(tenant.id):
        production.configure_pipeline(tenant_id=tenant.id, user=user,
                                      steps=[{"code": c, "is_active": True} for c in codes])


@pytest.fixture
def lab(tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        return catalog.create_list_value(tenant_id=tenant_a.id, user=admin_a, list_code="laboratoire",
                                         label="Labo export Abidjan")


def test_sample_then_conforming_result(client_a, chain, lab, tenant_a):
    dried = chain["d1"]["output_lot_id"]
    response = send(client_a, dried, laboratory=str(lab.id), sample_ref="ECH-2026-041")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["analysis_label"] == "Résidus de pesticides" and body["laboratory"] == "Labo export Abidjan"
    assert body["result"] is None
    assert [s["id"] for s in client_a.get(f"{SAMPLES}?pending=1").json()] == [body["id"]]
    done = result(client_a, body["id"], report_ref="RA-778")
    assert done.status_code == 201, done.json()
    assert done.json()["result"]["result"] == "conforme"
    assert client_a.get(f"{SAMPLES}?pending=1").json() == []
    with tenant_context(tenant_a.id):
        assert AuditLog.objects.filter(entity_type="labo.labsample").count() == 1
        assert AuditLog.objects.filter(entity_type="labo.labresult").count() == 1
        assert OutboxEvent.objects.filter(event_type="lab.sample_sent").count() == 1
        assert OutboxEvent.objects.filter(event_type="lab.result_recorded").count() == 1


def test_non_conforming_result_blocks_the_lot_and_needs_a_comment(client_a, chain):
    dried = chain["d1"]["output_lot_id"]
    sample = send(client_a, dried, "aflatoxines").json()
    assert result(client_a, sample["id"], "non_conforme").status_code == 400  # precision obligatoire
    response = result(client_a, sample["id"], "non_conforme", comment="Aflatoxine B1 6 µg/kg, limite 2")
    assert response.status_code == 201, response.json()
    lot = client_a.get(f"/api/v1/lots/{dried}/").json()
    assert lot["status"] == "bloque" and "laboratoire" in lot["block_reason"]


def test_one_result_per_sample_and_not_before_sending(client_a, chain):
    sample = send(client_a, chain["d1"]["output_lot_id"]).json()
    early = timezone.now() - datetime.timedelta(days=3)
    assert result(client_a, sample["id"], received_at=early.isoformat(), late_reason_code="oubli").status_code == 400
    assert result(client_a, sample["id"]).status_code == 201
    again = result(client_a, sample["id"])
    assert again.status_code == 400 and "nouvel échantillon" in str(again.json())


def test_other_analysis_needs_a_comment_and_packaging_is_refused(client_a, chain, orchard, tenant_a, admin_a):
    assert send(client_a, chain["d1"]["output_lot_id"], "autre").status_code == 400
    assert send(client_a, chain["d1"]["output_lot_id"], "autre", comment="Gluten").status_code == 201
    assert send(client_a, chain["d1"]["output_lot_id"], "inconnue").status_code == 400


def test_lab_tables_are_append_only(chain, client_a, tenant_a):
    from django.db import DatabaseError, transaction

    sample = send(client_a, chain["d1"]["output_lot_id"]).json()
    result(client_a, sample["id"])
    with tenant_context(tenant_a.id):
        for model in (LabSample, LabResult):
            with pytest.raises(DatabaseError), transaction.atomic():
                model.objects.update(updated_at=timezone.now())
            with pytest.raises(DatabaseError), transaction.atomic():
                model.objects.all().delete()


def test_disabled_module_refuses_samples(client_a, chain, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "analyses_labo", "is_active": False}])
    response = send(client_a, chain["d1"]["output_lot_id"])
    assert response.status_code == 400 and "désactivé" in str(response.json())
    assert client_a.get(OPTIONS).json()["active"] is False


def test_isolation_other_company_cannot_sample_or_answer(client_a, client_b, chain):
    assert send(client_b, chain["d1"]["output_lot_id"]).status_code == 404
    sample = send(client_a, chain["d1"]["output_lot_id"]).json()
    assert result(client_b, sample["id"]).status_code == 404
    assert client_b.get(SAMPLES).json() == []


# Option : pas d'expedition sans resultat conforme ----------------------------------------------------------------


def test_without_the_option_shipping_does_not_need_analyses(client_a, orchard, chain):
    assert ship(client_a, orchard, [(chain["c1"]["output_lot_id"], "1")]).status_code == 201


def test_option_refuses_lots_without_analysis_or_waiting_for_result(client_a, orchard, chain, tenant_a, admin_a):
    enable(tenant_a, admin_a, "labo_avant_expedition")
    carton = chain["c1"]["output_lot_id"]
    response = ship(client_a, orchard, [(carton, "1")])
    assert response.status_code == 400 and "aucune analyse" in str(response.json())
    sample = send(client_a, chain["d1"]["output_lot_id"]).json()  # le lot seche, parent des cartons
    response = ship(client_a, orchard, [(carton, "1")])
    assert response.status_code == 400 and "résultat attendu" in str(response.json())
    result(client_a, sample["id"])
    response = ship(client_a, orchard, [(carton, "1")])
    assert response.status_code == 201, response.json()


def test_option_refuses_non_conforming_until_a_conforming_counter_analysis(client_a, orchard, chain, tenant_a,
                                                                           admin_a):
    enable(tenant_a, admin_a, "labo_avant_expedition")
    carton = chain["c1"]["output_lot_id"]
    bad = send(client_a, chain["d1"]["output_lot_id"], "aflatoxines").json()
    result(client_a, bad["id"], "non_conforme", comment="Hors limite")
    response = ship(client_a, orchard, [(carton, "1")])
    assert response.status_code == 400 and "non conforme" in str(response.json())
    again = send(client_a, chain["d1"]["output_lot_id"], "aflatoxines").json()
    result(client_a, again["id"], report_ref="RA-779")
    assert ship(client_a, orchard, [(carton, "1")]).status_code == 201
