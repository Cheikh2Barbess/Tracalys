"""Fiche four : chariots (claies, temperature et humidite a l'entree et a la sortie). Fiche papier du pilote.
Un four ne melange jamais deux fruits dans une meme charge. Option activable par client (ecran Pipeline)."""

from decimal import Decimal

import pytest

from catalog import services as catalog
from core.tenancy import tenant_context
from production import services as production

URL = "/api/v1/production/trolleys/"


def load(orchard, lot, code="C-01", dryer="dryer1", **extra):
    data = {"equipment": str(orchard[dryer].id), "lot": str(lot.id), "trolley_code": code, "tray_count": 20,
            "temp_in_c": "65.0", "rh_in_pct": "40"}
    data.update(extra)
    return data


@pytest.fixture
def mango_lot(orchard, receive_fresh):
    return receive_fresh(orchard["p_bio"], "500")


def test_load_and_unload_a_trolley(client_a, orchard, mango_lot):
    response = client_a.post(URL, load(orchard, mango_lot, code=" c-01 "), format="json")
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["trolley_code"] == "C-01" and body["unloaded_at"] is None
    out = client_a.post(f"{URL}{body['id']}/unload/", {"temp_out_c": "62.5", "rh_out_pct": "18"}, format="json")
    assert out.status_code == 200, out.json()
    assert out.json()["rh_out_pct"] == "18.0" and out.json()["duration_hours"] is not None
    again = client_a.post(f"{URL}{body['id']}/unload/", {"temp_out_c": "62.5", "rh_out_pct": "18"}, format="json")
    assert again.status_code == 400
    day_sheet = client_a.get(URL).json()
    assert [t["trolley_code"] for t in day_sheet] == ["C-01"]


def test_no_two_fruits_in_the_same_dryer(client_a, orchard, mango_lot, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        pineapple = catalog.create_article(tenant_id=tenant_a.id, user=admin_a, code="ANF", name="Ananas frais",
                                           article_type="semi_fini", base_unit="kg", shelf_life_days=10)
        from lots import services as lots
        other = lots.receive_lot(tenant_id=tenant_a.id, user=admin_a, article=pineapple,
                                 supplier=orchard["producer"], quantity=Decimal("100"), unit="kg",
                                 organic_status="bio")
    assert client_a.post(URL, load(orchard, mango_lot), format="json").status_code == 201
    mixed = client_a.post(URL, load(orchard, other, code="C-02"), format="json")
    assert mixed.status_code == 400
    assert "mélange" in str(mixed.json())
    # Un autre four est libre.
    assert client_a.post(URL, load(orchard, other, code="C-02", dryer="dryer2"), format="json").status_code == 201


def test_same_trolley_cannot_be_inside_twice(client_a, orchard, mango_lot):
    assert client_a.post(URL, load(orchard, mango_lot), format="json").status_code == 201
    assert client_a.post(URL, load(orchard, mango_lot), format="json").status_code == 400


def test_readings_are_checked(client_a, orchard, mango_lot):
    response = client_a.post(URL, load(orchard, mango_lot, rh_in_pct="120"), format="json")
    assert response.status_code == 400
    created = client_a.post(URL, load(orchard, mango_lot), format="json").json()
    bad = client_a.post(f"{URL}{created['id']}/unload/", {"temp_out_c": "500", "rh_out_pct": "10"}, format="json")
    assert bad.status_code == 400


def test_only_a_dryer_takes_trolleys(client_a, orchard, mango_lot, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        table = production.create_equipment(tenant_id=tenant_a.id, user=admin_a, code="TRI-1", name="Table",
                                            equipment_type="tri")
    data = load(orchard, mango_lot)
    data["equipment"] = str(table.id)
    assert client_a.post(URL, data, format="json").status_code == 400


def test_cancel_keeps_the_line(client_a, orchard, mango_lot):
    created = client_a.post(URL, load(orchard, mango_lot), format="json").json()
    response = client_a.post(f"{URL}{created['id']}/cancel/", {"reason_code": "doublon"}, format="json")
    assert response.status_code == 200
    assert response.json()["cancelled"]["reason"] == "Chariot saisi en double"
    # Le chariot annule ne compte plus : le meme code peut rentrer.
    assert client_a.post(URL, load(orchard, mango_lot), format="json").status_code == 201


def test_disabled_option_refuses(client_a, orchard, mango_lot, tenant_a, admin_a):
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "releves_sechoir", "is_active": False}])
    assert client_a.post(URL, load(orchard, mango_lot), format="json").status_code == 400


def test_options_show_what_is_inside(client_a, orchard, mango_lot):
    client_a.post(URL, load(orchard, mango_lot), format="json")
    body = client_a.get(URL + "options/").json()
    inside = {d["code"]: d["inside_article"] for d in body["dryers"]}
    assert inside == {"SEC-1": "Mangue fraîche", "SEC-2": None}


def test_isolation_other_company(client_a, client_b, orchard, mango_lot):
    created = client_a.post(URL, load(orchard, mango_lot), format="json").json()
    assert client_b.post(f"{URL}{created['id']}/unload/", {"temp_out_c": "60", "rh_out_pct": "10"},
                         format="json").status_code == 404
    assert client_b.get(URL).json() == []
    assert client_b.post(URL, load(orchard, mango_lot), format="json").status_code == 400
