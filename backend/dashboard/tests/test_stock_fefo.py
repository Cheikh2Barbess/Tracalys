"""Stocks avances (seuils minimum, securite, maximum) et respect du FEFO.

Criteres d'acceptation :
- l'Admin regle par article un minimum, un stock de securite et un maximum (toute l'entreprise ou un site), en unite
  de base. Minimum <= securite <= maximum. Tout vide = plus de seuil. Au journal d'audit. Les autres roles lisent ;
- la tuile « Niveaux de stock » : rouge sous le minimum, jaune sous la securite ou au-dessus du maximum
  (surstock), vert sinon. Stock = lots disponibles non perimes. Jours de couverture sur 30 jours de sorties ;
- FEFO : quand une consommation ou une expedition prend un lot alors qu'un autre lot du meme article, au meme site,
  disponible, non perime, avec du stock, expire plus tot, l'ecart est enregistre (insertion seule). Les lots pris
  dans la meme operation ne comptent pas. La saisie n'est pas bloquee ;
- les ecrans Production et Expeditions disent quel lot prendre en premier ;
- la tuile « Respect du FEFO » : part des sorties sans ecart, liste des ecarts. Suit le filtre produit ;
- une autre entreprise ne voit ni ne regle rien (404).
"""

import datetime
from decimal import Decimal

import pytest
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.utils import timezone

from audit.models import AuditLog
from conftest import make_user
from core.tenancy import tenant_context
from lots import services as lots
from lots.models import FefoDeviation, Movement
from lots.tests.conftest import client_for
from tenants.models import User

DASH = "/api/v1/dashboard/"
LEVELS = "/api/v1/dashboard/stock-levels/"
RUNS = "/api/v1/production/runs/"

TODAY = timezone.localdate()
YESTERDAY = TODAY - datetime.timedelta(days=1)


def moment(day, hour):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))


def receive(tenant, user, orchard, kg, expires_in, day=None):
    with tenant_context(tenant.id):
        return lots.receive_lot(
            tenant_id=tenant.id, user=user, article=orchard["fresh"], supplier=orchard["producer"],
            supplier_lot_code="", quantity=Decimal(kg), unit="kg", date_type="ddm",
            expiry_date=TODAY + datetime.timedelta(days=expires_in), parcel=orchard["p_bio"],
            late_reason_code="ressaisie_papier", occurred_at=moment(day or YESTERDAY - datetime.timedelta(days=1), 8),
        )


def dry(client, orchard, inputs, kg_out="7", **extra):
    response = client.post(RUNS, {**extra,
        "step": "sechage", "output_article": str(orchard["dried"].id), "output_quantity": kg_out,
        "inputs": [{"lot": str(lot.id), "quantity": kg} for lot, kg in inputs],
        "equipment": str(orchard["dryer1"].id), "started_at": moment(YESTERDAY, 7).isoformat(),
        "ended_at": moment(YESTERDAY, 9).isoformat(), "late_reason_code": "ressaisie_papier",
    }, format="json")
    assert response.status_code == 201, response.json()
    return response.json()


@pytest.fixture
def two_lots(tenant_a, admin_a, orchard):
    """A expire dans 5 jours, B dans 10 jours : FEFO = A d'abord."""
    return receive(tenant_a, admin_a, orchard, "300", 5), receive(tenant_a, admin_a, orchard, "300", 10)


def deviations(tenant):
    with tenant_context(tenant.id):
        return list(FefoDeviation.objects.select_related("lot", "older_lot"))


def tiles(client, **params):
    response = client.get(DASH, {"days": 7, **params})
    assert response.status_code == 200, response.json()
    return {t["code"]: t for t in response.json()["tiles"]}


# FEFO ---------------------------------------------------------------------------------------------------------------


def test_fefo_respected(client_a, tenant_a, orchard, two_lots):
    a, _ = two_lots
    dry(client_a, orchard, [(a, "100")])
    assert deviations(tenant_a) == []


def test_fefo_bypass_is_recorded_but_not_blocked(client_a, tenant_a, orchard, two_lots):
    a, b = two_lots
    dry(client_a, orchard, [(b, "100")])
    [d] = deviations(tenant_a)
    assert d.lot_id == b.id and d.older_lot_id == a.id and d.days_earlier == 5
    assert d.movement.movement_type == Movement.Type.CONSOMMATION


def test_same_operation_and_unusable_lots_do_not_count(client_a, tenant_a, admin_a, orchard, two_lots):
    a, b = two_lots
    dry(client_a, orchard, [(b, "100"), (a, "100")])  # les deux dans la meme declaration
    assert deviations(tenant_a) == []
    # Un lot plus ancien bloque ne compte pas.
    assert client_a.post(f"/api/v1/lots/{a.id}/block/", {"reason_code": "contamination"},
                         format="json").status_code == 200
    dry(client_a, orchard, [(b, "100")])
    assert deviations(tenant_a) == []


def test_other_site_does_not_count(client_a, tenant_a, admin_a, orchard):
    from tenants import services as tenants

    with tenant_context(tenant_a.id):
        north = tenants.create_site(tenant_id=tenant_a.id, user=admin_a, name="Nord")
        south = tenants.create_site(tenant_id=tenant_a.id, user=admin_a, name="Sud")
        found = {}
        for name, site, days in (("old", north, 2), ("recent", south, 10)):
            found[name] = lots.receive_lot(
                tenant_id=tenant_a.id, user=admin_a, article=orchard["fresh"], supplier=orchard["producer"],
                supplier_lot_code="", quantity=Decimal("100"), unit="kg", date_type="ddm",
                expiry_date=TODAY + datetime.timedelta(days=days), parcel=orchard["p_bio"], site=site,
                late_reason_code="ressaisie_papier", occurred_at=moment(YESTERDAY - datetime.timedelta(days=1), 8),
            )
    dry(client_a, orchard, [(found["recent"], "50")], site=str(south.id))
    assert deviations(tenant_a) == []


def test_deviation_cannot_be_changed(client_a, tenant_a, orchard, two_lots):
    dry(client_a, orchard, [(two_lots[1], "100")])
    with tenant_context(tenant_a.id):
        for sql in ("UPDATE lots_fefodeviation SET days_earlier = 0", "DELETE FROM lots_fefodeviation"):
            with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(sql)


def test_production_options_name_the_lot_to_take_first(client_a, two_lots):
    a, b = two_lots
    rows = {r["id"]: r for r in client_a.get(f"{RUNS}options/").json()["lots"]}
    assert rows[str(a.id)]["fefo_first"] is True
    assert rows[str(b.id)]["fefo_first"] is False


def test_shipment_counts_only_older_lots_cleared_by_quality(client_a, tenant_a, admin_a, orchard):
    """Expedition : un lot plus ancien sans feu vert qualite ne pouvait pas partir, il ne compte pas."""
    with tenant_context(tenant_a.id):
        old, recent = (lots.receive_lot(
            tenant_id=tenant_a.id, user=admin_a, article=orchard["dried"], supplier=orchard["producer"],
            supplier_lot_code="", quantity=Decimal("100"), unit="kg", date_type="ddm",
            expiry_date=TODAY + datetime.timedelta(days=days), parcel=orchard["p_bio"],
        ) for days in (100, 200))
    assert client_a.post(f"/api/v1/lots/{recent.id}/quality-checks/", {"checks": {"humidite": "ok"}},
                         format="json").status_code == 201

    def ship(number):
        response = client_a.post("/api/v1/shipments/", {
            "customer": str(orchard["customer"].id), "container_number": number, "seal_number": "S-1",
            "export_document_ref": "COI-1", "lines": [{"lot": str(recent.id), "quantity": "10", "unit": "kg"}],
        }, format="json")
        assert response.status_code == 201, response.json()

    ship("MSCU1234566")
    assert deviations(tenant_a) == []
    rows = {r["id"]: r for r in client_a.get("/api/v1/shipments/options/").json()["lots"]}
    assert rows[str(recent.id)]["fefo_first"] is True and rows[str(old.id)]["fefo_first"] is False
    # Le lot plus ancien recoit son feu vert : prendre le recent devient un ecart.
    assert client_a.post(f"/api/v1/lots/{old.id}/quality-checks/", {"checks": {"humidite": "ok"}},
                         format="json").status_code == 201
    ship("MSCU1234566")
    [d] = deviations(tenant_a)
    assert d.older_lot_id == old.id and d.movement.movement_type == Movement.Type.EXPEDITION
    rows = {r["id"]: r for r in client_a.get("/api/v1/shipments/options/").json()["lots"]}
    assert rows[str(old.id)]["fefo_first"] is True and rows[str(recent.id)]["fefo_first"] is False


def test_fefo_tile(client_a, tenant_a, orchard, two_lots):
    a, b = two_lots
    dry(client_a, orchard, [(a, "100")])
    dry(client_a, orchard, [(b, "100")])
    tile = tiles(client_a)["fefo"]
    assert tile["value"] == 50 and tile["unit"] == "%"
    table = next(d for d in tile["detail"] if d["kind"] == "table")
    assert len(table["rows"]) == 1 and b.code in str(table["rows"][0]) and a.code in str(table["rows"][0])
    # Le role Operateur ne la voit pas, la Qualite si.
    quality = client_for(make_user(tenant_a, "qualite_fx", role=User.Role.QUALITE))
    assert "fefo" in tiles(quality)


def test_fefo_tile_follows_the_product_filter(client_a, tenant_a, admin_a, orchard, two_lots):
    from production import services as production

    dry(client_a, orchard, [(two_lots[1], "100")])
    with tenant_context(tenant_a.id):
        mango = production.create_route(tenant_id=tenant_a.id, user=admin_a, name="Mangue", steps=["sechage"],
                                        articles=[orchard["fresh"], orchard["dried"]])
        other = production.create_route(tenant_id=tenant_a.id, user=admin_a, name="Autre", steps=["sechage"],
                                        articles=[orchard["carton"]])
    assert tiles(client_a, product=str(mango.id))["fefo"]["value"] == 0
    assert tiles(client_a, product=str(other.id))["fefo"]["empty"]


# Seuils de stock ----------------------------------------------------------------------------------------------------


def put_level(client, article, **values):
    return client.put(LEVELS, {"article": str(article.id), **values}, format="json")


def test_admin_sets_levels_with_audit(client_a, tenant_a, orchard):
    response = put_level(client_a, orchard["fresh"], minimum="100", safety="200", maximum="1000")
    assert response.status_code == 200, response.json()
    row = response.json()
    assert row["minimum"] == "100.000" and row["safety"] == "200.000" and row["maximum"] == "1000.000"
    assert put_level(client_a, orchard["fresh"], minimum="300", safety="200").status_code == 400
    assert put_level(client_a, orchard["fresh"], minimum="-1").status_code == 400
    # Tout vide : plus de seuil.
    assert put_level(client_a, orchard["fresh"]).status_code == 200
    rows = {r["id"]: r for r in client_a.get(LEVELS).json()["articles"]}
    assert rows[str(orchard["fresh"].id)]["minimum"] is None
    with tenant_context(tenant_a.id):
        assert AuditLog.objects.filter(entity_type="dashboard.stocklevel").count() == 2


def test_only_admin_sets_levels(tenant_a, orchard):
    production = client_for(make_user(tenant_a, "chef_stock", role=User.Role.PRODUCTION))
    assert production.get(LEVELS).status_code == 200
    assert put_level(production, orchard["fresh"], minimum="100").status_code == 403


def test_stock_levels_tile(client_a, tenant_a, admin_a, orchard, two_lots):
    a, _ = two_lots
    dry(client_a, orchard, [(a, "300")])  # reste 300 kg de B, 300 kg consommes en 30 jours = 10 kg/jour
    put_level(client_a, orchard["fresh"], minimum="400", safety="500")
    tile = tiles(client_a)["stock_levels"]
    assert tile["status"] == "bad" and tile["value"] == 1
    table = next(d for d in tile["detail"] if d["kind"] == "table")
    row = table["rows"][0]
    assert "Mangue fraîche" in str(row) and "30 jours" in str(row)
    put_level(client_a, orchard["fresh"], minimum="100", safety="350")
    assert tiles(client_a)["stock_levels"]["status"] == "warn"
    put_level(client_a, orchard["fresh"], minimum="10", safety="20", maximum="200")
    tile = tiles(client_a)["stock_levels"]
    assert tile["status"] == "warn" and "Surstock" in str(tile["detail"])
    put_level(client_a, orchard["fresh"], minimum="10", safety="20", maximum="1000")
    assert tiles(client_a)["stock_levels"]["status"] == "ok"


def test_isolation_between_companies(client_a, client_b, orchard):
    put_level(client_a, orchard["fresh"], minimum="100")
    assert client_b.get(LEVELS).json()["articles"] == []
    assert put_level(client_b, orchard["fresh"], minimum="1").status_code == 404
