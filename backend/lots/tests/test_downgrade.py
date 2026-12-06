"""Declassement : des morceaux non conformes d'un lot deviennent un autre produit, la tracabilite est gardee.
Reponse du pilote (05/12/2026). Option activable par client (ecran Pipeline)."""

from decimal import Decimal

import pytest

from catalog import services as catalog
from core.tenancy import tenant_context
from lots import selectors
from production import services as production

RUNS = "/api/v1/production/runs/"


@pytest.fixture
def setup(client_a, orchard, receive_fresh, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        broken = catalog.create_article(tenant_id=tenant_a.id, user=admin_a, code="MGB", name="Mangue séchée brisures",
                                        article_type="semi_fini", base_unit="kg", shelf_life_days=300)
    fresh = receive_fresh(orchard["p_bio"], "1300")
    data = {"step": "sechage", "output_article": str(orchard["dried"].id), "output_quantity": "90",
            "inputs": [{"lot": str(fresh.id), "quantity": "1300"}]}
    dried = client_a.post(RUNS, data, format="json").json()
    return {"broken": broken, "dried_id": dried["output_lot_id"], "fresh": fresh}


def downgrade(client, setup, quantity="12.5", reason="brisures", **extra):
    data = {"target_article": str(setup["broken"].id), "quantity": quantity, "reason_code": reason}
    data.update(extra)
    return client.post(f"/api/v1/lots/{setup['dried_id']}/downgrade/", data, format="json")


def test_downgrade_creates_a_child_lot(client_a, setup, tenant_a):
    response = downgrade(client_a, setup)
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["article_name"] == "Mangue séchée brisures"
    assert body["reason"] == "Morceaux cassés ou brisures"
    assert body["organic_status"] == "bio"
    with tenant_context(tenant_a.id):
        assert selectors.lot_balance(setup["dried_id"]) == Decimal("77.5")
        assert selectors.lot_balance(body["lot_id"]) == Decimal("12.5")
    # Tracabilite : le lot declasse remonte jusqu'a la parcelle d'origine.
    up = client_a.get(f"/api/v1/traceability/upstream/?lot={body['lot_id']}").json()
    assert setup["fresh"].code in str(up)
    assert client_a.get("/api/v1/lots/downgrades/").json()[0]["lot_code"] == body["lot_code"]


def test_downgrade_cannot_exceed_stock(client_a, setup):
    assert downgrade(client_a, setup, quantity="91").status_code == 400


def test_same_product_or_raw_material_refused(client_a, setup, orchard):
    data = {"target_article": str(orchard["dried"].id), "quantity": "1", "reason_code": "brisures"}
    assert client_a.post(f"/api/v1/lots/{setup['dried_id']}/downgrade/", data, format="json").status_code == 400
    data["target_article"] = str(orchard["fresh"].id)
    assert client_a.post(f"/api/v1/lots/{setup['dried_id']}/downgrade/", data, format="json").status_code == 400


def test_other_reason_needs_a_comment(client_a, setup):
    assert downgrade(client_a, setup, reason="autre").status_code == 400
    assert downgrade(client_a, setup, reason="autre", comment="Odeur de fumée").status_code == 201


def test_blocked_lot_is_not_downgraded(client_a, setup):
    client_a.post(f"/api/v1/lots/{setup['dried_id']}/block/", {"reason_code": "contamination"}, format="json")
    assert downgrade(client_a, setup).status_code == 400


def test_disabled_option_refuses(client_a, setup, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "declassement", "is_active": False}])
    assert downgrade(client_a, setup).status_code == 400


def test_isolation_other_company(client_b, setup):
    assert downgrade(client_b, setup).status_code == 404
    assert client_b.get("/api/v1/lots/downgrades/").json() == []
