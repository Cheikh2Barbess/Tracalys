"""Retour en stock de murissement : fruits sortis pour la preparation puis remis en murissement (pas assez murs).
Fiche matiere premiere du pilote (colonne « retour stock mûr »). Option activable par client."""

from decimal import Decimal

from core.tenancy import tenant_context
from lots import selectors as lot_selectors
from production import services as production

URL = "/api/v1/production/runs/"


def run_payload(orchard, lot, quantity, returned=None, step="tri"):
    row = {"lot": str(lot.id), "quantity": quantity}
    if returned is not None:
        row["returned_quantity"] = returned
    return {"step": step, "inputs": [row], "output_article": str(orchard["fresh"].id), "output_quantity": "300"}


def test_returned_fruits_stay_in_the_lot(client_a, orchard, receive_fresh, tenant_a):
    lot = receive_fresh(orchard["p_bio"], "1000")
    response = client_a.post(URL, run_payload(orchard, lot, "300", "60", step="murissement"), format="json")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["inputs"][0]["returned_quantity"] == "60.000"
    assert body["input_quantity"] == "300.000"  # le rendement se calcule sur ce qui est vraiment consomme
    with tenant_context(tenant_a.id):
        assert lot_selectors.lot_balance(lot.id) == Decimal("700")
    detail = client_a.get(f"/api/v1/lots/{lot.id}/").json()
    consumption = next(m for m in detail["movements"] if m["movement_type"] == "consommation")
    assert "60" in consumption["reason"] and "mûrissement" in consumption["reason"]


def test_taken_out_cannot_exceed_stock(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "350")
    response = client_a.post(URL, run_payload(orchard, lot, "300", "60", step="murissement"), format="json")
    assert response.status_code == 400
    assert "inputs" in response.json()


def test_disabled_option_refuses_returns(client_a, orchard, receive_fresh, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "retour_murissement", "is_active": False}])
    lot = receive_fresh(orchard["p_bio"], "1000")
    response = client_a.post(URL, run_payload(orchard, lot, "300", "60", step="murissement"), format="json")
    assert response.status_code == 400
    ok = client_a.post(URL, run_payload(orchard, lot, "300", step="murissement"), format="json")
    assert ok.status_code == 201, ok.json()


def test_isolation_other_company_cannot_use_the_lot(client_b, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "1000")
    response = client_b.post(URL, run_payload(orchard, lot, "300", "60", step="murissement"), format="json")
    assert response.status_code == 400  # article et lot du client A : introuvables pour le client B
    assert "Introuvable." in str(response.json())
