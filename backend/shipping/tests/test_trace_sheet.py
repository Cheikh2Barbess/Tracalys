"""Fiche de tracabilite par lot pour le client (une expedition est toujours multi-lots). A imprimer en PDF.
Le nom des producteurs n'apparait que sur demande. Option activable par client (ecran Pipeline)."""

import datetime

from catalog import services as catalog
from core.tenancy import tenant_context
from production import services as production
from shipping.tests.test_shipments_and_recall import chain, run, ship  # noqa: F401 (fixture reutilisee)


def sheet_url(shipment_id, producers=False):
    return f"/api/v1/shipments/{shipment_id}/trace-sheet/" + ("?producers=1" if producers else "")


def test_one_sheet_per_lot_with_origin_and_quality(client_a, orchard, chain):
    shipment = ship(client_a, orchard, [(chain["c1"]["output_lot_id"], "10"), (chain["c2"]["output_lot_id"], "9")])
    assert shipment.status_code == 201, shipment.json()
    body = client_a.get(sheet_url(shipment.json()["id"])).json()
    assert body["shipment"]["container_number"] == "MSCU1234566"
    assert len(body["lots"]) == 2
    first = body["lots"][0]
    assert first["lot_code"] == chain["c1"]["output_lot_code"]
    assert first["quantity"] == "100.000"
    assert first["organic_status"] == "bio"
    assert first["quality"]["lot_code"] == chain["c1"]["output_lot_code"]
    assert [s["step"] for s in first["steps"]] == ["Séchage", "Conditionnement (cartons, sachets)"]
    assert [o["parcel_code"] for o in first["origins"]] == ["P-BIO"]
    assert "producer" not in first["origins"][0]
    assert first["summary"]["producers"] == 1


def test_producers_only_on_request(client_a, orchard, chain):
    shipment = ship(client_a, orchard, [(chain["c1"]["output_lot_id"], "10")]).json()
    body = client_a.get(sheet_url(shipment["id"], producers=True)).json()
    assert body["lots"][0]["origins"][0]["producer"] == "Producteur Un"


def test_variety_and_harvest_appear(client_a, orchard, tenant_a, admin_a):
    from lots import services as lots
    from decimal import Decimal
    with tenant_context(tenant_a.id):
        kent = catalog.create_list_value(tenant_id=tenant_a.id, user=admin_a, list_code="variete", label="Kent",
                                         article=orchard["fresh"])
        fresh = lots.receive_lot(tenant_id=tenant_a.id, user=admin_a, article=orchard["fresh"],
                                 supplier=orchard["producer"], quantity=Decimal("1300"), unit="kg",
                                 parcel=orchard["p_bio"], variety=kent,
                                 harvest_date=datetime.date.today() - datetime.timedelta(days=2),
                                 expiry_date=datetime.date.today() + datetime.timedelta(days=10), date_type="ddm")
    dried = run(client_a, "sechage", orchard["dried"], "100", [(fresh.id, "1300")])
    client_a.post(f"/api/v1/lots/{dried['output_lot_id']}/quality-checks/", {"checks": {"humidite": "ok"}},
                  format="json")
    data = {"customer": str(orchard["customer"].id), "lines": [{"lot": dried["output_lot_id"], "quantity": "50"}]}
    shipment = client_a.post("/api/v1/shipments/", data, format="json").json()
    lot = client_a.get(sheet_url(shipment["id"])).json()["lots"][0]
    assert lot["summary"]["varieties"] == ["Kent"]
    assert lot["origins"][0]["variety"] == "Kent"


def test_disabled_option_refuses(client_a, orchard, chain, tenant_a, admin_a):
    shipment = ship(client_a, orchard, [(chain["c1"]["output_lot_id"], "10")]).json()
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "fiche_client", "is_active": False}])
    assert client_a.get(sheet_url(shipment["id"])).status_code == 400


def test_isolation_other_company(client_a, client_b, orchard, chain):
    shipment = ship(client_a, orchard, [(chain["c1"]["output_lot_id"], "10")]).json()
    assert client_b.get(sheet_url(shipment["id"])).status_code == 404
