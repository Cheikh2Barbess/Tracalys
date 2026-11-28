"""Filtres du tableau de bord (produit, equipement, poste) et vues enregistrees.

Criteres d'acceptation :
- en plus du site et de la periode, le tableau de bord se filtre par produit (parcours), par equipement et par
  poste. Les chiffres des tuiles concernees ne comptent que ce qui correspond au filtre ;
- une tuile qui ne sait pas se filtrer par le filtre choisi est masquee, et la reponse dit lesquelles (jamais un
  chiffre global qui aurait l'air filtre). Les tuiles fictives sont masquees des qu'un filtre est actif ;
- la reponse donne les choix possibles (produits, equipements du site, postes actifs) et les filtres appliques ;
- l'export CSV d'une tuile suit les memes filtres ;
- un produit ou un equipement inconnu, ou d'une autre entreprise : 404 ;
- vues enregistrees : chaque utilisateur enregistre ses combinaisons (nom construit a partir des filtres, pas de
  texte libre), en marque une par defaut, en supprime. Il ne voit que les siennes. Au journal d'audit.
"""

import datetime
from decimal import Decimal

import pytest
from django.utils import timezone

from audit.models import AuditLog
from catalog import services as catalog
from catalog.selectors import allergen_codes
from conftest import make_user
from core.tenancy import tenant_context
from lots import services as lots
from lots.tests.conftest import client_for
from production import services as production
from tenants.models import User

DASH = "/api/v1/dashboard/"
EXPORT = "/api/v1/dashboard/export/"
VIEWS = "/api/v1/dashboard/views/"
RUNS = "/api/v1/production/runs/"
STOPS = "/api/v1/production/stops/"
SHIFTS = "/api/v1/production/shifts/"

YESTERDAY = timezone.localdate() - datetime.timedelta(days=1)


def moment(day, hour):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour)))


def receive(tenant, user, article, parcel, supplier, kg):
    with tenant_context(tenant.id):
        return lots.receive_lot(
            tenant_id=tenant.id, user=user, article=article, supplier=supplier, supplier_lot_code="",
            quantity=Decimal(kg), unit="kg", date_type="ddm", expiry_date=timezone.localdate() + datetime.timedelta(days=10),
            parcel=parcel, late_reason_code="ressaisie_papier", occurred_at=moment(YESTERDAY - datetime.timedelta(days=1), 8),
        )


def dry(client, lot, article, equipment, start, end, kg_in, kg_out):
    response = client.post(RUNS, {
        "step": "sechage", "output_article": str(article.id), "output_quantity": kg_out,
        "inputs": [{"lot": str(lot.id), "quantity": kg_in}], "equipment": str(equipment.id),
        "started_at": start.isoformat(), "ended_at": end.isoformat(), "late_reason_code": "ressaisie_papier",
    }, format="json")
    assert response.status_code == 201, response.json()


@pytest.fixture
def season(client_a, tenant_a, admin_a, orchard):
    """Deux produits (mangue, ananas), deux sechoirs, deux postes, des arrets.

    - mangue : 35 kg seches le matin au SEC-1 ;
    - ananas : 60 kg seches l'apres-midi au SEC-2 ;
    - arrets : 2 h au SEC-1 le matin, 3 h au SEC-2 l'apres-midi (pannes terminees).
    """
    assert client_a.put(SHIFTS, {"shifts": [{"code": "matin", "is_active": True},
                                            {"code": "apres_midi", "is_active": True}]},
                        format="json").status_code == 200
    absent = {c: "absent" for c in allergen_codes()}
    t, u = tenant_a.id, admin_a
    with tenant_context(t):
        fresh_p = catalog.create_article(tenant_id=t, user=u, code="ANF", name="Ananas frais", article_type="matiere",
                                         base_unit="kg", storage="ambiant", allergens=absent)
        dried_p = catalog.create_article(tenant_id=t, user=u, code="ANS", name="Ananas séché vrac",
                                         article_type="semi_fini", base_unit="kg", storage="ambiant",
                                         shelf_life_days=365)
        mango = production.create_route(tenant_id=t, user=u, name="Mangue séchée", steps=["sechage"],
                                        articles=[orchard["fresh"], orchard["dried"], orchard["carton"]])
        pineapple = production.create_route(tenant_id=t, user=u, name="Ananas séché", steps=["sechage"],
                                            articles=[fresh_p, dried_p])
    mango_lot = receive(tenant_a, admin_a, orchard["fresh"], orchard["p_bio"], orchard["producer"], "500")
    pine_lot = receive(tenant_a, admin_a, fresh_p, orchard["p_bio2"], orchard["producer2"], "400")
    dry(client_a, mango_lot, orchard["dried"], orchard["dryer1"], moment(YESTERDAY, 7), moment(YESTERDAY, 12), "500", "35")
    dry(client_a, pine_lot, dried_p, orchard["dryer2"], moment(YESTERDAY, 15), moment(YESTERDAY, 20), "400", "60")
    for equipment, start, end in ((orchard["dryer1"], 8, 10), (orchard["dryer2"], 16, 19)):
        assert client_a.post(STOPS, {"equipment": str(equipment.id), "cause_code": "panne_mecanique",
                                     "started_at": moment(YESTERDAY, start).isoformat(),
                                     "ended_at": moment(YESTERDAY, end).isoformat()},
                             format="json").status_code == 201
    return {"mango": mango, "pineapple": pineapple, "dried_p": dried_p}


def get(client, **params):
    response = client.get(DASH, {"days": 7, **params})
    assert response.status_code == 200, response.json()
    data = response.json()
    return data, {t["code"]: t for t in data["tiles"]}


def kg(text):
    return Decimal(str(text).replace(" kg", "").replace(" ", "").replace(",", "."))


def test_options_and_no_filter(client_a, season, orchard):
    data, tiles = get(client_a)
    options = data["filter_options"]
    assert {p["name"] for p in options["products"]} == {"Mangue séchée", "Ananas séché"}
    assert {e["code"] for e in options["equipment"]} >= {"SEC-1", "SEC-2"}
    assert [s["code"] for s in options["shifts"]] == ["matin", "apres_midi"]
    assert data["filters"] == {"product": None, "equipment": None, "shift": None}
    assert data["hidden_tiles"] == []
    assert tiles["produced"]["value"] == 95


def test_product_filter(client_a, season):
    data, tiles = get(client_a, product=str(season["mango"].id))
    assert data["filters"]["product"] == {"id": str(season["mango"].id), "name": "Mangue séchée"}
    assert tiles["produced"]["value"] == 35
    assert tiles["received"]["value"] == 500
    # Les arrets n'ont pas de produit : la tuile est masquee, et la reponse le dit.
    hidden = {t["code"] for t in data["hidden_tiles"]}
    assert "line_stops" not in tiles and "mttr" not in tiles
    assert all(t["title"] for t in data["hidden_tiles"])
    # Suivi par produit : seulement le produit choisi.
    assert "Ananas" not in str(tiles["products"]["detail"])


def test_equipment_filter(client_a, season, orchard):
    data, tiles = get(client_a, equipment=str(orchard["dryer2"].id))
    assert data["filters"]["equipment"]["code"] == "SEC-2"
    assert tiles["produced"]["value"] == 60
    assert tiles["line_stops"]["value"] == 3
    assert "received" not in tiles  # une reception ne passe pas par un sechoir
    assert "received" in {t["code"] for t in data["hidden_tiles"]}


def test_shift_filter(client_a, season):
    data, tiles = get(client_a, shift="matin")
    assert data["filters"]["shift"]["code"] == "matin"
    assert tiles["produced"]["value"] == 35
    assert tiles["line_stops"]["value"] == 2
    assert "shifts" not in tiles


def test_filters_combine_and_hide_fictive_tiles(client_a, season, orchard):
    assert client_a.put("/api/v1/dashboard/options/", {"fictive": True}, format="json").status_code == 200
    _, tiles = get(client_a)
    assert "fx_oee" in tiles
    data, tiles = get(client_a, product=str(season["mango"].id), shift="apres_midi")
    assert tiles["produced"]["empty"] or not tiles["produced"]["value"]
    assert "fx_oee" not in tiles and "fx_oee" in {t["code"] for t in data["hidden_tiles"]}


def test_export_follows_the_filters(client_a, season, orchard):
    response = client_a.post(EXPORT, {"kind": "tile", "tile": "produced", "days": 7,
                                      "equipment": str(orchard["dryer1"].id)}, format="json")
    assert response.status_code == 200
    text = response.content.decode("utf-8-sig")
    assert "SEC-1" in text and "SEC-2" not in text
    # Une tuile masquee par le filtre ne s'exporte pas.
    assert client_a.post(EXPORT, {"kind": "tile", "tile": "received", "days": 7,
                                  "equipment": str(orchard["dryer1"].id)}, format="json").status_code == 400


def test_unknown_or_foreign_filters(client_a, client_b, season, orchard):
    assert client_a.get(DASH, {"product": "00000000-0000-0000-0000-000000000000"}).status_code == 404
    assert client_b.get(DASH, {"product": str(season["mango"].id)}).status_code == 404
    assert client_b.get(DASH, {"equipment": str(orchard["dryer1"].id)}).status_code == 404
    assert client_a.get(DASH, {"shift": "inconnu"}).status_code == 400


# Vues enregistrees ------------------------------------------------------------------------------------------------


def test_saved_views(client_a, tenant_a, season, orchard):
    body = {"days": 30, "product": str(season["mango"].id), "shift": "matin"}
    response = client_a.post(VIEWS, body, format="json")
    assert response.status_code == 201, response.json()
    view = response.json()
    assert view["label"] == "Mangue séchée, Matin (6 h à 14 h), 30 derniers jours"
    assert view["is_default"] is False
    # Meme combinaison : pas de doublon.
    assert client_a.post(VIEWS, body, format="json").status_code == 400
    other = client_a.post(VIEWS, {"days": 7, "equipment": str(orchard["dryer1"].id)}, format="json").json()
    assert other["label"] == "SEC-1 Séchoir 1, 7 derniers jours"
    # Une seule vue par defaut.
    assert client_a.post(f"{VIEWS}{view['id']}/default/").status_code == 200
    assert client_a.post(f"{VIEWS}{other['id']}/default/").status_code == 200
    rows = {v["id"]: v for v in client_a.get(VIEWS).json()}
    assert rows[other["id"]]["is_default"] and not rows[view["id"]]["is_default"]
    # Retirer le « par defaut ».
    assert client_a.delete(f"{VIEWS}{other['id']}/default/").status_code == 200
    assert not any(v["is_default"] for v in client_a.get(VIEWS).json())
    assert client_a.delete(f"{VIEWS}{view['id']}/").status_code == 204
    assert [v["id"] for v in client_a.get(VIEWS).json()] == [other["id"]]
    with tenant_context(tenant_a.id):
        assert AuditLog.objects.filter(entity_type="dashboard.savedview").count() >= 3


def test_views_are_personal(client_a, tenant_a, season):
    view = client_a.post(VIEWS, {"days": 30, "product": str(season["mango"].id)}, format="json").json()
    colleague = client_for(make_user(tenant_a, "chef_vue", role=User.Role.PRODUCTION))
    assert colleague.get(VIEWS).json() == []
    assert colleague.delete(f"{VIEWS}{view['id']}/").status_code == 404
    assert colleague.post(f"{VIEWS}{view['id']}/default/").status_code == 404


def test_views_isolation_between_companies(client_a, client_b, season):
    view = client_a.post(VIEWS, {"days": 30}, format="json").json()
    assert client_b.get(VIEWS).json() == []
    assert client_b.delete(f"{VIEWS}{view['id']}/").status_code == 404
    assert client_b.post(VIEWS, {"days": 30, "product": str(season["mango"].id)}, format="json").status_code == 404
