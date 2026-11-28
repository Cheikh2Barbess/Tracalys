"""Plusieurs sites (usines) au tableau de bord.

Criteres d'acceptation :
- le tableau de bord, l'ecart, le rapport et l'export se filtrent par site. Sans filtre : toute l'entreprise ;
- une tuile « Sites » compare les sites : recu, seche, expedie, arrets en cours, lots bloques, declarations du jour ;
- une cible peut etre fixee pour un site. Filtre sur un site : ses cibles seulement. Sans filtre : la somme ;
- l'Admin rattache un utilisateur a un site (journal d'audit). Cet utilisateur ne voit que son site au tableau de
  bord : demander un autre site renvoie 404, et la liste des sites proposes ne contient que le sien ;
- le site d'une autre entreprise est introuvable (404), comme filtre et comme rattachement.
"""

import datetime
from decimal import Decimal

import pytest
from django.utils import timezone

from audit.models import AuditLog
from conftest import make_user
from core.tenancy import tenant_context
from dashboard.tests.test_gap import at
from lots import services as lots
from lots.tests.conftest import client_for
from production import services as production
from tenants.models import Site, User

DASH = "/api/v1/dashboard/"
TARGETS = "/api/v1/dashboard/targets/"
REPORT = "/api/v1/dashboard/report/"
EXPORT = "/api/v1/dashboard/export/"
GAP = "/api/v1/dashboard/gap/"
RUNS = "/api/v1/production/runs/"
USERS = "/api/v1/users/"


@pytest.fixture
def two_sites(tenant_a, admin_a, orchard):
    """Usine Nord (sechoir 1) et Usine Sud (sechoir 2)."""
    with tenant_context(tenant_a.id):
        north = Site.objects.create(tenant=tenant_a, name="Usine Nord")
        south = Site.objects.create(tenant=tenant_a, name="Usine Sud")
        for code, site in (("dryer1", north), ("dryer2", south)):
            production.update_equipment(tenant_id=tenant_a.id, user=admin_a, equipment=orchard[code], site=site)
    return north, south


def receive(orchard, tenant, user, site, kg, minutes_ago=120):
    with tenant_context(tenant.id):
        return lots.receive_lot(
            tenant_id=tenant.id, user=user, article=orchard["fresh"], supplier=orchard["producer"],
            supplier_lot_code="", quantity=Decimal(kg), unit="kg", date_type="ddm",
            expiry_date=datetime.date.today() + datetime.timedelta(days=10), parcel=orchard["p_bio"], site=site,
            late_reason_code="ressaisie_papier", occurred_at=timezone.now() - datetime.timedelta(minutes=minutes_ago),
        )


def dry(client, orchard, lot, kg_in, kg_out, equipment):
    response = client.post(RUNS, {"step": "sechage", "output_article": str(orchard["dried"].id),
                                  "output_quantity": kg_out, "inputs": [{"lot": str(lot.id), "quantity": kg_in}],
                                  "equipment": str(orchard[equipment].id), "started_at": at(100),
                                  "ended_at": at(10), "late_reason_code": "ressaisie_papier"}, format="json")
    assert response.status_code == 201, response.json()


def tiles(client, **params):
    response = client.get(DASH, params)
    assert response.status_code == 200, response.json()
    return {t["code"]: t for t in response.json()["tiles"]}


@pytest.fixture
def activity(client_a, orchard, tenant_a, admin_a, two_sites):
    north, south = two_sites
    lot_n = receive(orchard, tenant_a, admin_a, north, "500")
    lot_s = receive(orchard, tenant_a, admin_a, south, "300")
    dry(client_a, orchard, lot_n, "500", "35", "dryer1")
    dry(client_a, orchard, lot_s, "300", "20", "dryer2")
    return north, south


def set_target(client, orchard, kg, site=None):
    months = [None] * 12
    months[timezone.localdate().month - 1] = kg
    body = {"article": str(orchard["dried"].id), "year": timezone.localdate().year, "months": months}
    if site is not None:
        body["site"] = str(site.id)
    return client.put(TARGETS, body, format="json")


def test_filter_by_site(client_a, activity):
    north, south = activity
    assert tiles(client_a)["received"]["value"] == 800
    assert tiles(client_a, site=north.id)["received"]["value"] == 500
    assert tiles(client_a, site=south.id)["produced"]["value"] == 20
    body = client_a.get(DASH, {"site": north.id}).json()
    assert body["site"] == {"id": str(north.id), "name": "Usine Nord"}
    assert [s["name"] for s in body["sites"]] == ["Usine Nord", "Usine Sud"]
    assert body["site_locked"] is False


def test_sites_tile_compares_sites(client_a, activity):
    tile = tiles(client_a)["sites"]
    assert tile["value"] == 2
    table = next(d for d in tile["detail"] if d["kind"] == "table")
    rows = {r[0]["text"] if isinstance(r[0], dict) else r[0]: r for r in table["rows"]}
    assert set(rows) == {"Usine Nord", "Usine Sud"}
    assert "500" in str(rows["Usine Nord"][1]) and "35" in str(rows["Usine Nord"][2])
    # Avec un filtre de site, la tuile de comparaison n'a plus de sens : elle n'est pas affichee.
    assert "sites" not in tiles(client_a, site=activity[0].id)


def test_targets_per_site(client_a, orchard, activity):
    north, south = activity
    assert set_target(client_a, orchard, "1000", north).status_code == 200
    assert set_target(client_a, orchard, "600", south).status_code == 200
    by_site = client_a.get(TARGETS, {"year": timezone.localdate().year, "site": north.id}).json()
    row = next(r for r in by_site["articles"] if r["id"] == str(orchard["dried"].id))
    assert row["months"][timezone.localdate().month - 1] == 1000
    today = timezone.localdate()
    days = (datetime.date(today.year + today.month // 12, today.month % 12 + 1, 1) - datetime.timedelta(days=1)).day
    north_tile = tiles(client_a, site=north.id)["targets"]
    assert north_tile["value"] == pytest.approx(35 * 100 / (1000 * today.day / days), abs=0.1)
    all_tile = tiles(client_a)["targets"]
    assert all_tile["value"] == pytest.approx(55 * 100 / (1600 * today.day / days), abs=0.1)
    # La cible d'un site ne touche pas celle de l'autre.
    assert set_target(client_a, orchard, "700", north).status_code == 400  # changement sans motif
    gap = client_a.get(GAP, {"site": south.id}).json()
    assert gap["site"]["id"] == str(south.id)


def test_user_attached_to_a_site(client_a, orchard, tenant_a, activity):
    north, south = activity
    reader = make_user(tenant_a, "lecteur_nord", role=User.Role.LECTURE)
    response = client_a.patch(f"{USERS}{reader.id}/", {"site": str(north.id)}, format="json")
    assert response.status_code == 200, response.json()
    assert response.json()["site"] == {"id": str(north.id), "name": "Usine Nord"}
    log = AuditLog.objects.filter(entity_id=reader.id, action="update").latest("created_at")
    assert log.new_values["site"] == "Usine Nord"

    client = client_for(User.objects.get(pk=reader.id))
    body = client.get(DASH).json()
    assert body["site"]["id"] == str(north.id) and body["site_locked"] is True
    assert [s["name"] for s in body["sites"]] == ["Usine Nord"]
    found = {t["code"]: t for t in body["tiles"]}
    assert found["received"]["value"] == 500
    assert client.get(DASH, {"site": south.id}).status_code == 404
    assert client.get(REPORT, {"site": south.id}).status_code == 404
    assert client.get(GAP, {"site": south.id}).status_code == 404
    report = client.get(REPORT).json()
    assert report["site"]["id"] == str(north.id)
    assert client.get("/api/v1/auth/me/").json()["site"] == {"id": str(north.id), "name": "Usine Nord"}


def test_export_is_filtered_and_recorded_with_site(client_a, activity):
    north, _ = activity
    response = client_a.post(EXPORT, {"kind": "report", "month": timezone.localdate().strftime("%Y-%m"),
                                      "site": str(north.id)}, format="json")
    assert response.status_code == 200
    log = AuditLog.objects.filter(action="export").latest("created_at")
    assert log.new_values["params"]["site"] == str(north.id)


def test_isolation_between_companies(client_a, client_b, admin_b, tenant_b, activity):
    north, _ = activity
    assert client_b.get(DASH, {"site": north.id}).status_code == 404
    assert client_b.get(REPORT, {"site": north.id}).status_code == 404
    other = make_user(tenant_b, "lecteur_b", role=User.Role.LECTURE)
    response = client_b.patch(f"{USERS}{other.id}/", {"site": str(north.id)}, format="json")
    assert response.status_code == 400
    assert client_b.get(DASH).json()["sites"] == []


def test_site_filter_with_company_targets_only_says_so(client_a, orchard, activity):
    north, _ = activity
    assert set_target(client_a, orchard, "1000").status_code == 200
    tile = tiles(client_a, site=north.id)["targets"]
    assert tile["empty"] is True and "toute l'entreprise" in tile["subtitle"]
    # La tuile de comparaison des sites dit d'ou viennent ses chiffres (derniere saisie).
    assert tiles(client_a)["sites"]["last_entry"] is not None
