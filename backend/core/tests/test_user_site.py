"""Utilisateur rattache a un site (decision du proprietaire, 2026-11-28).

Criteres d'acceptation :
- un utilisateur rattache a un site ne voit, dans les listes, que ce qui concerne son site : lots, receptions,
  transferts (au depart ou a l'arrivee de son site), demandes de validation, declarations d'etape, arrets,
  equipements, expeditions, actions, bilan matiere, sites proposes ;
- il ne saisit que pour son site : une reception, une declaration ou une expedition sur un autre site est refusee,
  sans site precise c'est son site ;
- un objet d'un autre site est introuvable (404) pour lui : declaration, arret, lot a bloquer ou a controler,
  expedition, action, mouvement a annuler ;
- la tracabilite et le rappel restent sur toute l'entreprise : il suit un lot passe par un autre site ;
- un utilisateur sans site voit toute l'entreprise, comme avant.
"""

import datetime

import pytest

from conftest import make_user
from core.tenancy import tenant_context
from dashboard.tests.test_gap import STOPS, at
from dashboard.tests.test_sites import RUNS, dry, receive, two_sites  # noqa: F401 (fixture)
from lots.tests.conftest import client_for
from tenants.models import User

LOTS = "/api/v1/lots/"
RECEPTIONS = "/api/v1/lots/receptions/"
TRANSFERS = "/api/v1/lots/transfers/"
EQUIPMENT = "/api/v1/equipment/"
SITES = "/api/v1/sites/"
BALANCE = "/api/v1/production/balance/"
ACTIONS = "/api/v1/actions/"
DOWNSTREAM = "/api/v1/traceability/downstream/"


@pytest.fixture
def world(client_a, orchard, tenant_a, admin_a, two_sites):
    """Une reception et un sechage dans chaque usine, un arret sur chaque sechoir, un utilisateur Production
    rattache a l'usine Nord."""
    north, south = two_sites
    lot_n = receive(orchard, tenant_a, admin_a, north, "500")
    lot_s = receive(orchard, tenant_a, admin_a, south, "300")
    dry(client_a, orchard, lot_n, "500", "35", "dryer1")
    dry(client_a, orchard, lot_s, "300", "20", "dryer2")
    stops = {}
    for code in ("dryer1", "dryer2"):
        response = client_a.post(STOPS, {"equipment": str(orchard[code].id), "cause_code": "panne_mecanique",
                                         "started_at": at(30)}, format="json")
        assert response.status_code == 201, response.json()
        stops[code] = response.json()["id"]
    with tenant_context(tenant_a.id):
        user = make_user(tenant_a, "prod_nord", role=User.Role.PRODUCTION)
        User.objects.filter(pk=user.id).update(site=north)
        user = User.objects.select_related("site").get(pk=user.id)
    return {"north": north, "south": south, "lot_n": lot_n, "lot_s": lot_s, "stops": stops,
            "client": client_for(user), "user": user}


def codes(rows, key="code"):
    return {r[key] for r in rows}


def test_lists_show_only_the_user_site(client_a, orchard, world):
    client, north, south = world["client"], world["north"], world["south"]
    lots = client.get(LOTS).json()
    assert lots and all(lot["site"] == str(north.id) for lot in lots)
    assert len(client_a.get(LOTS).json()) > len(lots)
    assert codes(client.get(RECEPTIONS).json(), "lot_code") == {world["lot_n"].code}
    runs = client.get(RUNS).json()
    assert runs and {r["site_name"] for r in runs} == {"Usine Nord"}
    stops = client.get(STOPS).json()
    assert [s["id"] for s in stops] == [world["stops"]["dryer1"]]
    assert codes(client.get(EQUIPMENT).json()) == {"SEC-1"}
    assert [s["name"] for s in client.get(SITES).json()] == ["Usine Nord"]
    balance = client.get(BALANCE).json()
    assert [s["name"] for s in balance["sites"]] == ["Usine Nord"]
    options = client.get(f"{RUNS}options/").json()
    assert [s["name"] for s in options["sites"]] == ["Usine Nord"]
    assert codes(options["equipment"]) == {"SEC-1"}
    assert [s["name"] for s in client.get(f"{RECEPTIONS}options/").json()["sites"]] == ["Usine Nord"]
    # L'admin sans site voit les deux usines.
    assert len(client_a.get(STOPS).json()) == 2
    assert [s["name"] for s in client_a.get(SITES).json()] == ["Usine Nord", "Usine Sud"]


def test_entries_go_to_the_user_site(orchard, world):
    client, north, south = world["client"], world["north"], world["south"]
    body = {"article": str(orchard["fresh"].id), "supplier": str(orchard["producer"].id), "quantity": "100",
            "unit": "kg", "parcel": str(orchard["p_bio"].id), "date_type": "ddm",
            "expiry_date": (datetime.date.today() + datetime.timedelta(days=10)).isoformat()}
    response = client.post(RECEPTIONS, {**body, "site": str(south.id)}, format="json")
    assert response.status_code == 400 and "site" in response.json()
    response = client.post(RECEPTIONS, body, format="json")
    assert response.status_code == 201, response.json()
    assert response.json()["site"] == str(north.id)
    # Sechoir de l'usine Sud : refuse, meme en ne precisant pas le site.
    response = client.post(RUNS, {"step": "sechage", "output_article": str(orchard["dried"].id),
                                  "output_quantity": "5", "inputs": [{"lot": str(response.json()["id"]),
                                                                      "quantity": "50"}],
                                  "equipment": str(orchard["dryer2"].id), "started_at": at(60), "ended_at": at(5),
                                  "late_reason_code": "ressaisie_papier"}, format="json")
    assert response.status_code in (400, 404)
    response = client.post(STOPS, {"equipment": str(orchard["dryer2"].id), "cause_code": "panne_mecanique",
                                   "started_at": at(10)}, format="json")
    assert response.status_code in (400, 404)


def test_other_site_objects_are_not_found(world):
    client = world["client"]
    run_s = next(r for r in client_for(User.objects.filter(username="admin_a").first()).get(RUNS).json()
                 if r["site_name"] == "Usine Sud")
    assert client.get(f"{RUNS}{run_s['id']}/").status_code == 404
    assert client.post(f"{RUNS}{run_s['id']}/cancel/", {"reason_code": "erreur_saisie"},
                       format="json").status_code == 404
    assert client.post(f"{STOPS}{world['stops']['dryer2']}/end/", {"ended_at": at(1)},
                       format="json").status_code == 404
    lot_s = world["lot_s"]
    assert client.post(f"{LOTS}{lot_s.id}/block/", {"reason_code": "suspicion_contamination"},
                       format="json").status_code == 404
    response = client.post("/api/v1/approvals/", {"lot": str(lot_s.id), "action": "scrap",
                                                  "reason_code": "autre", "comment": "test"}, format="json")
    assert response.status_code == 400 and "lot" in response.json()
    assert client.post(TRANSFERS, {"lot": str(lot_s.id), "to_site": str(world["north"].id)},
                       format="json").status_code == 404
    # Son propre arret, lui, se termine.
    assert client.post(f"{STOPS}{world['stops']['dryer1']}/end/", {"ended_at": at(1)},
                       format="json").status_code == 200


def test_traceability_stays_company_wide(world):
    client = world["client"]
    response = client.get(DOWNSTREAM, {"lot": str(world["lot_s"].id)})
    assert response.status_code == 200
    assert world["lot_s"].code in str(response.json())
    assert client.get(f"{LOTS}{world['lot_s'].id}/").status_code == 200  # fiche du lot : partie de la tracabilite


def test_actions_follow_the_site(client_a, world):
    for code in ("dryer1", "dryer2"):
        response = client_a.post(f"{ACTIONS}call/", {"line_stop": world["stops"][code], "action_type": "maintenance"},
                                 format="json")
        assert response.status_code == 201, response.json()
    mine = world["client"].get(ACTIONS).json()
    assert len(mine) == 1 and mine[0]["line_stop"]["id"] == world["stops"]["dryer1"]
    other = next(a for a in client_a.get(ACTIONS).json() if a["line_stop"]["id"] == world["stops"]["dryer2"])
    assert world["client"].get(f"{ACTIONS}{other['id']}/").status_code == 404


def test_isolation_between_companies(client_b, world):
    assert client_b.get(LOTS).json() == []
    assert client_b.get(f"{LOTS}{world['lot_n'].id}/").status_code == 404


def test_real_login_of_a_user_attached_to_a_site(world):
    """Connexion par le vrai ecran (pas force_authenticate) : la session ne connait pas encore l'entreprise, le
    site doit quand meme etre lu (regression : erreur 500 a la connexion)."""
    from rest_framework.test import APIClient

    from conftest import PASSWORD

    from django.db import connection

    # Dans un test, tout tient dans une transaction : on efface l'entreprise laissee par les requetes d'avant,
    # comme au debut d'une vraie requete de connexion.
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('app.tenant_id', '', true)")
    client = APIClient()
    response = client.post("/api/v1/auth/login/", {"username": "prod_nord", "password": PASSWORD}, format="json")
    assert response.status_code == 200, response.content
    assert response.json()["site"] == {"id": str(world["north"].id), "name": "Usine Nord"}
    assert client.get("/api/v1/auth/me/").json()["site"]["name"] == "Usine Nord"
