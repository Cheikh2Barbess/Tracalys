"""Reception, fiche papier du pilote (05/12/2026) : variete et date de recolte, code parcelle obligatoire en option,
camion et transporteur, pesee par palette. Chaque option s'active ou se desactive par client (ecran Pipeline)."""

import datetime

import pytest

from catalog import services as catalog
from core.tenancy import tenant_context
from lots.models import ReceptionPallet
from production import services as production

URL = "/api/v1/lots/receptions/"
TODAY = datetime.date.today()


@pytest.fixture
def lists(tenant_a, admin_a, orchard):
    with tenant_context(tenant_a.id):
        return {
            "kent": catalog.create_list_value(tenant_id=tenant_a.id, user=admin_a, list_code="variete", label="Kent",
                                              article=orchard["fresh"]),
            "amelie": catalog.create_list_value(tenant_id=tenant_a.id, user=admin_a, list_code="variete",
                                                label="Amélie", article=orchard["fresh"]),
            "carrier": catalog.create_list_value(tenant_id=tenant_a.id, user=admin_a, list_code="transporteur",
                                                 label="Transports du Nord"),
        }


def payload(orchard, lists, **extra):
    data = {
        "article": str(orchard["fresh"].id), "supplier": str(orchard["producer"].id), "quantity": "100",
        "unit": "kg", "visual_ok": True, "parcel": str(orchard["p_bio"].id), "date_type": "ddm",
        "expiry_date": (TODAY + datetime.timedelta(days=10)).isoformat(), "variety": str(lists["kent"].id),
        "harvest_date": (TODAY - datetime.timedelta(days=1)).isoformat(),
    }
    data.update(extra)
    return {k: v for k, v in data.items() if v is not None}


def set_module(tenant, user, code, active):
    with tenant_context(tenant.id):
        production.configure_pipeline(tenant_id=tenant.id, user=user, steps=[{"code": code, "is_active": active}])


# Variete et date de recolte ------------------------------------------------------------------


def test_variety_and_harvest_date_are_kept_on_the_lot(client_a, orchard, lists):
    response = client_a.post(URL, payload(orchard, lists), format="json")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["variety_name"] == "Kent"
    assert body["harvest_date"] == (TODAY - datetime.timedelta(days=1)).isoformat()
    row = client_a.get(URL).json()[0]
    assert row["variety_name"] == "Kent"


def test_fruit_with_varieties_requires_variety_and_harvest_date(client_a, orchard, lists):
    response = client_a.post(URL, payload(orchard, lists, variety=None, harvest_date=None), format="json")
    assert response.status_code == 400
    assert set(response.json()) >= {"variety", "harvest_date"}


def test_harvest_after_reception_is_refused(client_a, orchard, lists):
    data = payload(orchard, lists, harvest_date=(TODAY + datetime.timedelta(days=2)).isoformat())
    response = client_a.post(URL, data, format="json")
    assert response.status_code == 400
    assert "harvest_date" in response.json()


def test_variety_of_another_article_is_refused(client_a, orchard, lists, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        other = catalog.create_list_value(tenant_id=tenant_a.id, user=admin_a, list_code="variete", label="Kent",
                                          article=orchard["dried"])
    response = client_a.post(URL, payload(orchard, lists, variety=str(other.id)), format="json")
    assert response.status_code == 400
    assert "variety" in response.json()


def test_article_without_varieties_needs_none(client_a, orchard):
    data = {"article": str(orchard["fresh"].id), "supplier": str(orchard["producer"].id), "quantity": "5",
            "unit": "kg", "parcel": str(orchard["p_bio"].id), "date_type": "ddm",
            "expiry_date": (TODAY + datetime.timedelta(days=10)).isoformat()}
    assert client_a.post(URL, data, format="json").status_code == 201


def test_disabled_variety_option_refuses_the_fields(client_a, orchard, lists, tenant_a, admin_a):
    set_module(tenant_a, admin_a, "variete_recolte", False)
    response = client_a.post(URL, payload(orchard, lists), format="json")
    assert response.status_code == 400
    ok = client_a.post(URL, payload(orchard, lists, variety=None, harvest_date=None), format="json")
    assert ok.status_code == 201, ok.json()


# Code parcelle obligatoire (option desactivee par defaut) ------------------------------------------


def test_parcel_is_optional_by_default(client_a, orchard, lists):
    data = payload(orchard, lists, parcel=None, organic_status="bio")
    assert client_a.post(URL, data, format="json").status_code == 201


def test_parcel_required_when_the_client_turns_the_option_on(client_a, orchard, lists, tenant_a, admin_a):
    set_module(tenant_a, admin_a, "parcelle_obligatoire", True)
    response = client_a.post(URL, payload(orchard, lists, parcel=None, organic_status="bio"), format="json")
    assert response.status_code == 400
    assert "parcel" in response.json()
    assert client_a.post(URL, payload(orchard, lists), format="json").status_code == 201
    options = client_a.get(URL + "options/").json()["options"]
    assert options["parcelle_obligatoire"] is True


# Camion et transporteur -----------------------------------------------------------------------


def test_truck_plate_is_normalized_and_carrier_kept(client_a, orchard, lists):
    data = payload(orchard, lists, truck_plate="  1234 fh   01 ", carrier=str(lists["carrier"].id))
    body = client_a.post(URL, data, format="json").json()
    assert body["truck_plate"] == "1234 FH 01"
    assert body["carrier_name"] == "Transports du Nord"


def test_truck_plate_rejects_odd_characters(client_a, orchard, lists):
    response = client_a.post(URL, payload(orchard, lists, truck_plate="AB$12"), format="json")
    assert response.status_code == 400
    assert "truck_plate" in response.json()


def test_a_variety_is_not_a_carrier(client_a, orchard, lists):
    response = client_a.post(URL, payload(orchard, lists, carrier=str(lists["kent"].id)), format="json")
    assert response.status_code == 400


# Pesee par palette -----------------------------------------------------------------------------


def pallets():
    return [
        {"crate_count": 40, "pallet_tare_kg": "25", "fruit_weight_kg": "800", "waste_kg": "12.5"},
        {"crate_count": 38, "pallet_tare_kg": "24", "fruit_weight_kg": "760"},
    ]


def test_pallets_compute_the_lot_quantity(client_a, orchard, lists, tenant_a):
    data = payload(orchard, lists, quantity=None, unit=None, pallets=pallets())
    response = client_a.post(URL, data, format="json")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["balance"] == "1547.500"  # 800 + 760 - 12,5
    assert [p["crate_count"] for p in body["pallets"]] == [40, 38]
    row = client_a.get(URL).json()[0]
    assert row["pallet_count"] == 2 and row["crate_count"] == 78 and row["waste_kg"] == "12.500"


def test_pallet_quantity_cannot_contradict(client_a, orchard, lists):
    response = client_a.post(URL, payload(orchard, lists, pallets=pallets()), format="json")
    assert response.status_code == 400
    assert "quantity" in response.json()


def test_waste_above_fruit_is_refused(client_a, orchard, lists):
    bad = [{"crate_count": 3, "pallet_tare_kg": "20", "fruit_weight_kg": "50", "waste_kg": "60"}]
    response = client_a.post(URL, payload(orchard, lists, quantity=None, pallets=bad), format="json")
    assert response.status_code == 400
    assert "pallets" in response.json()


def test_pallets_only_for_kg_articles(client_a, orchard, lists):
    data = {"article": str(orchard["box"].id), "supplier": str(orchard["producer"].id), "visual_ok": True,
            "pallets": pallets()}
    response = client_a.post(URL, data, format="json")
    assert response.status_code == 400
    assert "pallets" in response.json()


def test_pallets_are_append_only(client_a, orchard, lists, tenant_a):
    client_a.post(URL, payload(orchard, lists, quantity=None, pallets=pallets()), format="json")
    from django.db import DatabaseError, transaction
    with tenant_context(tenant_a.id):
        pallet = ReceptionPallet.objects.first()
        with pytest.raises(DatabaseError), transaction.atomic():
            ReceptionPallet.objects.filter(pk=pallet.pk).update(crate_count=1)


def test_disabled_weighing_refuses_pallets(client_a, orchard, lists, tenant_a, admin_a):
    set_module(tenant_a, admin_a, "pesee_tare", False)
    response = client_a.post(URL, payload(orchard, lists, quantity=None, pallets=pallets()), format="json")
    assert response.status_code == 400


# Listes de choix et isolation ----------------------------------------------------------------------


def test_options_give_varieties_and_carriers(client_a, orchard, lists):
    body = client_a.get(URL + "options/").json()
    fresh = next(a for a in body["articles"] if a["code"] == "MGF")
    assert sorted(v["label"] for v in fresh["varieties"]) == ["Amélie", "Kent"]
    assert [c["label"] for c in body["carriers"]] == ["Transports du Nord"]
    assert body["options"] == {"variete_recolte": True, "parcelle_obligatoire": False,
                               "camion_transporteur": True, "pesee_tare": True, "tri_entree": True}


def test_list_values_api(client_a, orchard):
    created = client_a.post("/api/v1/list-values/", {"list_code": "variete", "label": "Brooks",
                                                     "article": str(orchard["fresh"].id)}, format="json")
    assert created.status_code == 201, created.json()
    dup = client_a.post("/api/v1/list-values/", {"list_code": "variete", "label": "brooks",
                                                 "article": str(orchard["fresh"].id)}, format="json")
    assert dup.status_code == 400
    no_article = client_a.post("/api/v1/list-values/", {"list_code": "variete", "label": "X"}, format="json")
    assert no_article.status_code == 400
    off = client_a.patch(f"/api/v1/list-values/{created.json()['id']}/", {"is_active": False}, format="json")
    assert off.json()["is_active"] is False
    assert client_a.get("/api/v1/list-values/?list_code=variete&active=true").json() == []


def test_isolation_list_value_of_other_company(client_a, client_b, orchard, lists):
    assert client_b.patch(f"/api/v1/list-values/{lists['kent'].id}/", {"label": "X"}, format="json").status_code == 404
    assert client_b.get("/api/v1/list-values/").json() == []
