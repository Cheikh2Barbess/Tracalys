"""Tri a la reception (rappel du pilote, 08/12/2026) : les mangues recues sont triees. Le tri se fait avant la
pesee (reponse du proprietaire) : il se saisit palette par palette a la reception, ou a l'ecran Tri apres coup. Pourris et abimes sont
ecartes, chacun avec sa quantite. Les murs partent au lavage, les pas murs au murissement. Les deux deviennent
des lots enfants du lot recu, pour la tracabilite et le rendement. Option activable par client."""

from decimal import Decimal

import pytest
from django.db import connection

from core.tenancy import tenant_context
from lots import selectors
from lots.models import ReceptionSort
from production import services as production

URL = "/api/v1/lots/sorts/"
RUNS = "/api/v1/production/runs/"


def sort(client, lot, ripe="600", unripe="250", rotten="80", damaged="70", **extra):
    data = {"lot": str(lot.id), "ripe_quantity": ripe, "unripe_quantity": unripe, "rotten_quantity": rotten,
            "damaged_quantity": damaged}
    data.update(extra)
    return client.post(URL, data, format="json")


def test_sort_records_each_category_and_creates_child_lots(client_a, orchard, receive_fresh, tenant_a):
    lot = receive_fresh(orchard["p_bio"], "1000")
    response = sort(client_a, lot)
    assert response.status_code == 201, response.json()
    body = response.json()
    assert (body["ripe_quantity"], body["unripe_quantity"]) == ("600.000", "250.000")
    assert (body["rotten_quantity"], body["damaged_quantity"]) == ("80.000", "70.000")
    assert body["sorted_quantity"] == "1000.000"
    assert body["good_pct"] == "85.0"
    with tenant_context(tenant_a.id):
        assert selectors.lot_balance(lot.id) == Decimal("0")
        assert selectors.lot_balance(body["ripe_lot_id"]) == Decimal("600")
        assert selectors.lot_balance(body["unripe_lot_id"]) == Decimal("250")
    ripe = client_a.get(f"/api/v1/lots/{body['ripe_lot_id']}/").json()
    assert ripe["organic_status"] == "bio"
    up = client_a.get(f"/api/v1/traceability/upstream/?lot={body['unripe_lot_id']}").json()
    assert lot.code in str(up)
    detail = client_a.get(f"/api/v1/lots/{lot.id}/").json()
    exit_ = next(m for m in detail["movements"] if m["movement_type"] == "consommation")
    assert "pourris" in exit_["reason"] and "abîmés" in exit_["reason"]
    assert client_a.get(URL).json()[0]["id"] == body["id"]


def test_partial_sort_keeps_the_rest_in_the_reception_lot(client_a, orchard, receive_fresh, tenant_a):
    lot = receive_fresh(orchard["p_bio"], "1000")
    assert sort(client_a, lot, ripe="300", unripe="0", rotten="20", damaged="0").status_code == 201
    with tenant_context(tenant_a.id):
        assert selectors.lot_balance(lot.id) == Decimal("680")
    assert sort(client_a, lot, ripe="600", unripe="80", rotten="0", damaged="0").status_code == 201


def test_cannot_sort_more_than_stock(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "500")
    assert sort(client_a, lot).status_code == 400


def test_empty_or_negative_sort_refused(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "500")
    assert sort(client_a, lot, ripe="0", unripe="0", rotten="0", damaged="0").status_code == 400
    assert sort(client_a, lot, ripe="-1", unripe="0", rotten="0", damaged="0").status_code == 400


def test_sorted_child_lot_cannot_be_sorted_again(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "1000")
    ripe_id = sort(client_a, lot).json()["ripe_lot_id"]
    response = client_a.post(URL, {"lot": ripe_id, "ripe_quantity": "10"}, format="json")
    assert response.status_code == 400
    assert ripe_id not in str(client_a.get(f"{URL}options/").json()["lots"])


def test_unripe_lot_goes_to_ripening_only(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "1000")
    body = sort(client_a, lot).json()
    dry = {"step": "sechage", "output_article": str(orchard["dried"].id), "output_quantity": "10",
           "inputs": [{"lot": body["unripe_lot_id"], "quantity": "150"}]}
    response = client_a.post(RUNS, dry, format="json")
    assert response.status_code == 400
    assert "mûrissement" in str(response.json())
    ripen = {"step": "murissement", "output_article": str(orchard["fresh"].id), "output_quantity": "240",
             "inputs": [{"lot": body["unripe_lot_id"], "quantity": "250"}]}
    ripened = client_a.post(RUNS, ripen, format="json")
    assert ripened.status_code == 201, ripened.json()
    dry["inputs"] = [{"lot": ripened.json()["output_lot_id"], "quantity": "150"}]
    assert client_a.post(RUNS, dry, format="json").status_code == 201
    dry["inputs"] = [{"lot": body["ripe_lot_id"], "quantity": "150"}]
    assert client_a.post(RUNS, dry, format="json").status_code == 201


def test_register_traces_sorted_lots_back_to_the_reception_lot(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "1000")
    body = sort(client_a, lot).json()
    dry = {"step": "sechage", "output_article": str(orchard["dried"].id), "output_quantity": "36",
           "inputs": [{"lot": body["ripe_lot_id"], "quantity": "600"}]}
    dried = client_a.post(RUNS, dry, format="json").json()
    pack = {"step": "conditionnement", "output_article": str(orchard["carton"].id), "output_quantity": "36",
            "inputs": [{"lot": dried["output_lot_id"], "quantity": "36"}]}
    assert client_a.post(RUNS, pack, format="json").status_code == 201
    rows = client_a.get("/api/v1/production/register/").json()["rows"]
    origins = rows[0]["origins"]
    assert [o["code"] for o in origins] == [lot.code]
    assert origins[0]["quantity"] == "600.000"


def test_disabled_option_refuses(client_a, orchard, receive_fresh, tenant_a, admin_a):
    lot = receive_fresh(orchard["p_bio"], "1000")
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "tri_entree", "is_active": False}])
    assert sort(client_a, lot).status_code == 400


def test_sort_rows_are_append_only(client_a, orchard, receive_fresh, tenant_a):
    lot = receive_fresh(orchard["p_bio"], "1000")
    sort_id = sort(client_a, lot).json()["id"]
    with tenant_context(tenant_a.id):
        with pytest.raises(Exception):
            with connection.cursor() as cursor, transaction_savepoint():
                cursor.execute("UPDATE lots_receptionsort SET rotten_quantity = 0 WHERE id = %s", [sort_id])
        assert ReceptionSort.objects.get(pk=sort_id).rotten_quantity == Decimal("80")


def transaction_savepoint():
    from django.db import transaction

    return transaction.atomic()


def test_isolation_other_company(client_a, client_b, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "1000")
    assert sort(client_b, lot).status_code == 404
    assert sort(client_a, lot).status_code == 201
    assert client_b.get(URL).json() == []
    assert client_b.get(f"{URL}options/").json()["lots"] == []


# Tri avant la pesee (reponse du proprietaire, 08/12/2026) : saisi palette par palette a la reception -------------

from lots.tests.test_reception_details import lists, payload  # noqa: E402,F401

RECEPTIONS = "/api/v1/lots/receptions/"


def sorted_pallets():
    return [
        {"crate_count": 40, "pallet_tare_kg": "25", "fruit_weight_kg": "800", "ripeness": "mur",
         "rotten_kg": "10", "damaged_kg": "15"},
        {"crate_count": 38, "pallet_tare_kg": "24", "fruit_weight_kg": "760", "ripeness": "mur", "rotten_kg": "5"},
        {"crate_count": 20, "pallet_tare_kg": "24", "fruit_weight_kg": "400", "ripeness": "pas_mur",
         "damaged_kg": "8"},
    ]


def test_reception_with_sorted_pallets_creates_ripe_and_unripe_lots(client_a, orchard, lists, tenant_a):
    response = client_a.post(RECEPTIONS, payload(orchard, lists, quantity=None, unit=None, pallets=sorted_pallets()),
                             format="json")
    assert response.status_code == 201, response.json()
    lot = response.json()
    assert [p["ripeness"] for p in lot["pallets"]] == ["mur", "mur", "pas_mur"]
    assert lot["pallets"][0]["waste_kg"] == "25.000"  # pourris plus abimes
    row = client_a.get(URL).json()[0]
    assert row["at_reception"] is True and row["source_lot_code"] == lot["code"]
    # Murs : 800 - 25 + 760 - 5. Pas murs : 400 - 8. Ecartes : 15 pourris, 23 abimes.
    assert (row["ripe_quantity"], row["unripe_quantity"]) == ("1530.000", "392.000")
    assert (row["rotten_quantity"], row["damaged_quantity"]) == ("15.000", "23.000")
    assert row["sorted_quantity"] == "1960.000"
    with tenant_context(tenant_a.id):
        assert selectors.lot_balance(lot["id"]) == Decimal("0")
        assert selectors.lot_balance(row["ripe_lot_id"]) == Decimal("1530")
        assert selectors.lot_balance(row["unripe_lot_id"]) == Decimal("392")
    up = client_a.get(f"/api/v1/traceability/upstream/?lot={row['unripe_lot_id']}").json()
    assert lot["code"] in str(up)


def test_every_pallet_needs_its_ripeness(client_a, orchard, lists):
    pallets = sorted_pallets()
    pallets[1]["ripeness"] = ""
    response = client_a.post(RECEPTIONS, payload(orchard, lists, quantity=None, unit=None, pallets=pallets),
                             format="json")
    assert response.status_code == 400
    assert "maturité" in str(response.json())


def test_waste_must_match_rotten_plus_damaged(client_a, orchard, lists):
    pallets = sorted_pallets()
    pallets[0]["waste_kg"] = "30"
    response = client_a.post(RECEPTIONS, payload(orchard, lists, quantity=None, unit=None, pallets=pallets),
                             format="json")
    assert response.status_code == 400


def test_pallet_sort_refused_when_option_off(client_a, orchard, lists, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "tri_entree", "is_active": False}])
    response = client_a.post(RECEPTIONS, payload(orchard, lists, quantity=None, unit=None, pallets=sorted_pallets()),
                             format="json")
    assert response.status_code == 400


def test_non_conforming_reception_cannot_be_sorted_by_pallet(client_a, orchard, lists):
    data = payload(orchard, lists, quantity=None, unit=None, pallets=sorted_pallets(), visual_ok=False,
                   reason_code="temperature")
    response = client_a.post(RECEPTIONS, data, format="json")
    assert response.status_code == 400
    assert "bloqué" in str(response.json())
