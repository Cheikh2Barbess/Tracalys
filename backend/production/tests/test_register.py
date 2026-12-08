"""Registre de production, comme le registre papier du pilote (08/12/2026) : une ligne par lot fini, avec le lot
matiere d'origine, le volume traite, le volume fini, l'ecart, les colis et les sachets."""

from decimal import Decimal

import pytest

from core.tenancy import tenant_context
from dashboard.models import DataExport
from production import services as production

RUNS = "/api/v1/production/runs/"
REGISTER = "/api/v1/production/register/"


def run(client, step, article, kg, inputs, unit="", **extra):
    data = {"step": step, "output_article": str(article.id), "output_quantity": kg, "output_unit": unit,
            "inputs": [{"lot": str(lot_id), "quantity": q} for lot_id, q in inputs], **extra}
    response = client.post(RUNS, data, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


@pytest.fixture
def season(client_a, orchard, receive_fresh):
    """Un lot de reception seche en une fois, puis ensache en deux jours (60 kg et 40 kg)."""
    fresh = receive_fresh(orchard["p_bio"], "1300")
    dried = run(client_a, "sechage", orchard["dried"], "100", [(fresh.id, "1300")])
    day1 = run(client_a, "conditionnement", orchard["carton"], "60", [(dried["output_lot_id"], "60")],
               package_count=5, bag_count=24)
    day2 = run(client_a, "conditionnement", orchard["carton"], "40", [(dried["output_lot_id"], "40")])
    return {"fresh": fresh, "dried": dried, "day1": day1, "day2": day2}


def test_one_row_per_finished_lot_with_treated_volume_from_genealogy(client_a, season):
    response = client_a.get(REGISTER)
    assert response.status_code == 200, response.json()
    body = response.json()
    rows = {r["lot_code"]: r for r in body["rows"]}
    first = rows[season["day1"]["output_lot_code"]]
    # 60 kg sur 100 kg du lot seche : 60 % des 1 300 kg de fruits frais.
    assert Decimal(first["treated_quantity"]) == Decimal("780")
    assert Decimal(first["output_quantity"]) == Decimal("60")
    assert Decimal(first["gap_quantity"]) == Decimal("720")
    assert Decimal(first["yield_pct"]) == Decimal("7.69")
    assert [o["code"] for o in first["origins"]] == [season["fresh"].code]
    assert first["package_count"] == 5 and first["bag_count"] == 24 and Decimal(first["bag_avg"]) == Decimal("2.5")
    second = rows[season["day2"]["output_lot_code"]]
    assert Decimal(second["treated_quantity"]) == Decimal("520") and second["bag_count"] is None
    assert Decimal(body["totals"]["treated_quantity"]) == Decimal("1300")
    assert body["totals"]["package_count"] == 5 and body["totals"]["bag_count"] == 24


def test_a_pallet_of_cartons_is_not_a_new_row(client_a, orchard, season):
    run(client_a, "palettisation", orchard["carton"], "60", [(season["day1"]["output_lot_id"], "60")])
    assert len(client_a.get(REGISTER).json()["rows"]) == 2


def test_two_reception_lots_are_both_listed(client_a, orchard, receive_fresh):
    a = receive_fresh(orchard["p_bio"], "1000")
    b = receive_fresh(orchard["p_bio2"], "500")
    dried = run(client_a, "sechage", orchard["dried"], "90", [(a.id, "1000"), (b.id, "500")])
    run(client_a, "conditionnement", orchard["carton"], "90", [(dried["output_lot_id"], "90")])
    row = client_a.get(REGISTER).json()["rows"][0]
    assert {o["code"]: Decimal(o["quantity"]) for o in row["origins"]} == {a.code: Decimal("1000"),
                                                                           b.code: Decimal("500")}


def test_cancelled_declaration_leaves_the_register(client_a, season):
    lot = season["day2"]
    response = client_a.post(f"{RUNS}{lot['id']}/cancel/", {"reason_code": "erreur_saisie"}, format="json")
    assert response.status_code == 200, response.json()
    assert len(client_a.get(REGISTER).json()["rows"]) == 1


def test_csv_export_is_recorded(client_a, season, tenant_a):
    response = client_a.post(f"{REGISTER}export/", {}, format="json")
    assert response.status_code == 200
    text = response.content.decode("utf-8-sig")
    assert text.startswith("Date de préparation;N° lot MP")
    assert season["day1"]["output_lot_code"] in text and "780,000" in text
    with tenant_context(tenant_a.id):
        assert DataExport.objects.filter(kind="registre", row_count=2).count() == 1


def test_date_filter_and_disabled_module(client_a, season, tenant_a, admin_a):
    assert client_a.get(f"{REGISTER}?date_to=2020-01-01").json()["rows"] == []
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "registre_production", "is_active": False}])
    assert client_a.get(REGISTER).status_code == 400


def test_isolation_other_company_sees_an_empty_register(client_b, season):
    response = client_b.get(REGISTER)
    assert response.status_code == 200
    assert response.json()["rows"] == []
