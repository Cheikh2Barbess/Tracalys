"""Reponses du pilote (08/12/2026) : flux frais export (tri, lavage, calibrage, cartons avec n° de lot), colis et
sachets comptes au conditionnement, et option « aucun melange de lots de reception »."""

import pytest

from catalog import services as catalog
from core.tenancy import tenant_context
from production import services as production
from production.tests.test_register import run

RUNS = "/api/v1/production/runs/"


def set_module(tenant, user, code, active=True):
    with tenant_context(tenant.id):
        production.configure_pipeline(tenant_id=tenant.id, user=user, steps=[{"code": code, "is_active": active}])


def post(client, step, article, kg, inputs, **extra):
    data = {"step": step, "output_article": str(article.id), "output_quantity": kg,
            "inputs": [{"lot": str(lot_id), "quantity": q} for lot_id, q in inputs], **extra}
    return client.post(RUNS, data, format="json")


@pytest.fixture
def fresh_export(tenant_a, admin_a, orchard):
    """Mangue fraiche calibree (semi-fini), carton de mangue fraiche export (fini), calibres 8 et 10."""
    t, u = tenant_a.id, admin_a
    with tenant_context(t):
        r = {
            "calibrated": catalog.create_article(tenant_id=t, user=u, code="MGFK", name="Mangue fraîche calibrée",
                                                 article_type="semi_fini", base_unit="kg", storage="ambiant"),
            "export": catalog.create_article(tenant_id=t, user=u, code="MGFE", name="Mangue fraîche export, carton",
                                             article_type="fini", base_unit="kg", storage="ambiant"),
            "c8": catalog.create_list_value(tenant_id=t, user=u, list_code="calibre", label="8"),
            "c10": catalog.create_list_value(tenant_id=t, user=u, list_code="calibre", label="10"),
            "lab": catalog.create_list_value(tenant_id=t, user=u, list_code="laboratoire", label="Labo"),
        }
    set_module(tenant_a, admin_a, "calibrage")
    return r


# Calibrage des fruits frais ----------------------------------------------------------------------------------------


def test_calibration_needs_a_caliber_from_the_list(client_a, orchard, receive_fresh, fresh_export):
    lot = receive_fresh(orchard["p_bio"], "500")
    missing = post(client_a, "calibrage", fresh_export["calibrated"], "200", [(lot.id, "200")])
    assert missing.status_code == 400 and "caliber" in missing.json()
    wrong = post(client_a, "calibrage", fresh_export["calibrated"], "200", [(lot.id, "200")],
                 caliber=str(fresh_export["lab"].id))
    assert wrong.status_code == 400 and "caliber" in wrong.json()
    ok = post(client_a, "calibrage", fresh_export["calibrated"], "200", [(lot.id, "200")],
              caliber=str(fresh_export["c8"].id))
    assert ok.status_code == 201, ok.json()
    assert ok.json()["caliber_label"] == "8"


def test_cartons_inherit_the_caliber_and_keep_a_lot_number(client_a, orchard, receive_fresh, fresh_export):
    lot = receive_fresh(orchard["p_bio"], "500")
    sized = run(client_a, "calibrage", fresh_export["calibrated"], "480", [(lot.id, "500")],
                caliber=str(fresh_export["c10"].id))
    cartons = run(client_a, "conditionnement", fresh_export["export"], "480", [(sized["output_lot_id"], "480")],
                  package_count=120)
    assert cartons["caliber_label"] == "10" and cartons["package_count"] == 120 and cartons["output_lot_code"]
    detail = client_a.get(f"/api/v1/lots/{cartons['output_lot_id']}/").json()
    assert detail["organic_status"] == "bio"


def test_caliber_is_refused_outside_calibration(client_a, orchard, receive_fresh, fresh_export):
    lot = receive_fresh(orchard["p_bio"], "500")
    response = post(client_a, "sechage", orchard["dried"], "10", [(lot.id, "100")], caliber=str(fresh_export["c8"].id))
    assert response.status_code == 400 and "caliber" in response.json()


def test_isolation_caliber_of_another_company_is_not_found(client_b, orchard, receive_fresh, fresh_export):
    lot = receive_fresh(orchard["p_bio"], "500")
    response = post(client_b, "calibrage", fresh_export["calibrated"], "200", [(lot.id, "200")],
                    caliber=str(fresh_export["c8"].id))
    assert response.status_code == 400 and "Introuvable." in str(response.json())


# Colis et sachets ------------------------------------------------------------------------------------------------


def test_packages_and_bags_only_at_packing(client_a, orchard, receive_fresh):
    lot = receive_fresh(orchard["p_bio"], "1300")
    response = post(client_a, "sechage", orchard["dried"], "100", [(lot.id, "1300")], package_count=10)
    assert response.status_code == 400 and "package_count" in response.json()
    dried = response = run(client_a, "sechage", orchard["dried"], "100", [(lot.id, "1300")])
    fewer = post(client_a, "conditionnement", orchard["carton"], "50", [(dried["output_lot_id"], "50")],
                 package_count=10, bag_count=5)
    assert fewer.status_code == 400 and "bag_count" in fewer.json()
    ok = post(client_a, "conditionnement", orchard["carton"], "50", [(dried["output_lot_id"], "50")],
              package_count=4, bag_count=20)
    assert ok.status_code == 201, ok.json()
    assert ok.json()["package_count"] == 4 and ok.json()["bag_count"] == 20


def test_disabled_option_refuses_counts(client_a, orchard, receive_fresh, tenant_a, admin_a):
    set_module(tenant_a, admin_a, "colis_sachets", False)
    lot = receive_fresh(orchard["p_bio"], "1300")
    dried = run(client_a, "sechage", orchard["dried"], "100", [(lot.id, "1300")])
    response = post(client_a, "conditionnement", orchard["carton"], "50", [(dried["output_lot_id"], "50")],
                    bag_count=20)
    assert response.status_code == 400 and "désactivé" in str(response.json())


# Aucun melange de lots de reception -------------------------------------------------------------------------------


def test_mixing_is_allowed_while_the_option_is_off(client_a, orchard, receive_fresh):
    a = receive_fresh(orchard["p_bio"], "1000")
    b = receive_fresh(orchard["p_bio2"], "1000")
    assert post(client_a, "sechage", orchard["dried"], "100", [(a.id, "1000"), (b.id, "1000")]).status_code == 201


def test_option_refuses_two_reception_lots_even_several_steps_later(client_a, orchard, receive_fresh, tenant_a,
                                                                    admin_a):
    set_module(tenant_a, admin_a, "sans_melange")
    a = receive_fresh(orchard["p_bio"], "1000")
    b = receive_fresh(orchard["p_bio2"], "1000")
    direct = post(client_a, "sechage", orchard["dried"], "100", [(a.id, "1000"), (b.id, "1000")])
    assert direct.status_code == 400 and "Mélange interdit" in str(direct.json())
    da = run(client_a, "sechage", orchard["dried"], "70", [(a.id, "1000")])
    db = run(client_a, "sechage", orchard["dried"], "70", [(b.id, "1000")])
    later = post(client_a, "conditionnement", orchard["carton"], "100",
                 [(da["output_lot_id"], "50"), (db["output_lot_id"], "50")])
    assert later.status_code == 400 and a.code in str(later.json()) and b.code in str(later.json())


def test_option_accepts_split_lots_of_the_same_reception(client_a, orchard, receive_fresh, tenant_a, admin_a):
    set_module(tenant_a, admin_a, "sans_melange")
    a = receive_fresh(orchard["p_bio"], "2000")
    d1 = run(client_a, "sechage", orchard["dried"], "70", [(a.id, "1000")], equipment=str(orchard["dryer1"].id))
    d2 = run(client_a, "sechage", orchard["dried"], "70", [(a.id, "1000")], equipment=str(orchard["dryer2"].id))
    ok = post(client_a, "conditionnement", orchard["carton"], "100",
              [(d1["output_lot_id"], "50"), (d2["output_lot_id"], "50")])
    assert ok.status_code == 201, ok.json()
