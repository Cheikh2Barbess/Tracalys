"""Controle qualite : aw, pH et durete (reponses du pilote, 05/12/2026). Option activable par client.
Avec une specification sur l'article (aw ou pH maximum), le critere se deduit de la mesure."""

from decimal import Decimal

import pytest

from catalog import services as catalog
from core.tenancy import tenant_context
from production import services as production

RUNS = "/api/v1/production/runs/"


@pytest.fixture
def dried_lot(client_a, orchard, receive_fresh, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        catalog.update_article(tenant_id=tenant_a.id, user=admin_a, article=orchard["dried"],
                               aw_max=Decimal("0.650"), ph_max=Decimal("4.50"))
    fresh = receive_fresh(orchard["p_bio"], "1300")
    data = {"step": "sechage", "output_article": str(orchard["dried"].id), "output_quantity": "90",
            "inputs": [{"lot": str(fresh.id), "quantity": "1300"}]}
    response = client_a.post(RUNS, data, format="json")
    assert response.status_code == 201, response.json()
    return response.json()["output_lot_id"]


def url(lot_id):
    return f"/api/v1/lots/{lot_id}/quality-checks/"


def test_measures_within_spec_are_conform(client_a, dried_lot):
    body = client_a.post(url(dried_lot), {"checks": {"durete": "ok"}, "aw": "0.58", "ph": "3.9"},
                         format="json").json()
    check = body["quality_checks"][0]
    assert check["result"] == "conforme"
    assert check["checks"] == {"durete": "ok", "aw": "ok", "ph": "ok"}
    assert check["aw"] == "0.580" and check["ph"] == "3.90"


def test_aw_above_spec_blocks_the_lot_even_if_ticked_ok(client_a, dried_lot):
    body = client_a.post(url(dried_lot), {"checks": {"aw": "ok"}, "aw": "0.72"}, format="json").json()
    assert body["status"] == "bloque"
    assert body["quality_checks"][0]["checks"]["aw"] == "nok"
    assert "activité de l'eau" in body["block_reason"]


def test_measures_out_of_range_are_refused(client_a, dried_lot):
    assert client_a.post(url(dried_lot), {"checks": {"durete": "ok"}, "aw": "1.5"}, format="json").status_code == 400
    assert client_a.post(url(dried_lot), {"checks": {"durete": "ok"}, "ph": "15"}, format="json").status_code == 400


def test_article_spec_is_checked(client_a, orchard):
    response = client_a.patch(f"/api/v1/articles/{orchard['dried'].id}/", {"aw_max": "2"}, format="json")
    assert response.status_code == 400
    assert "aw_max" in response.json()


def test_disabled_option_hides_and_refuses(client_a, dried_lot, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "aw_ph_durete", "is_active": False}])
    options = client_a.get("/api/v1/lots/quality-checks/options/").json()
    assert options["measures"] is False
    assert "durete" not in [c["code"] for c in options["criteria"]]
    assert client_a.post(url(dried_lot), {"checks": {"durete": "ok"}}, format="json").status_code == 400
    assert client_a.post(url(dried_lot), {"checks": {"humidite": "ok"}, "aw": "0.5"}, format="json").status_code == 400
    assert client_a.post(url(dried_lot), {"checks": {"humidite": "ok"}}, format="json").status_code == 201


def test_isolation_other_company(client_b, dried_lot):
    assert client_b.post(url(dried_lot), {"checks": {"durete": "ok"}, "aw": "0.5"}, format="json").status_code == 404
