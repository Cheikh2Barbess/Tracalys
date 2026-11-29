"""Postes (equipes) et passation de poste.

Criteres d'acceptation :
- chaque entreprise choisit ses postes dans une liste fermee (journee normale, poste de jour, matin, apres-midi,
  nuit) et regle leurs heures. Aucun poste actif par defaut. Reglage par l'Admin seulement, au journal d'audit ;
- une declaration d'etape ou un arret porte un poste : choisi dans la liste des postes actifs, ou, sans choix,
  le poste dont les heures contiennent le debut. Un poste de nuit passe minuit. Sans poste actif : pas de poste ;
- la passation de poste : l'equipe sortante choisit son poste, des points codes (« Autre » demande une precision,
  un lot ou un equipement quand le point le demande), et Tracalys joint un resume fige du poste (declarations,
  arrets, arrets en cours, lots bloques, actions ouvertes). L'equipe entrante en prend connaissance une fois,
  pas l'auteur. Une passation ne se modifie pas (insertion seule) ;
- un utilisateur rattache a un site ne voit et ne cree que les passations de son site ;
- le tableau de bord compare les postes (kilos seches, declarations, arrets non planifies) et montre la derniere
  passation (a lire : jaune, lue : vert) ;
- une autre entreprise ne voit rien (404).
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
from events.models import OutboxEvent
from lots import services as lots
from lots.models import Lot
from lots.tests.conftest import client_for
from tenants.models import Site, User

SHIFTS = "/api/v1/production/shifts/"
RUNS = "/api/v1/production/runs/"
STOPS = "/api/v1/production/stops/"
HANDOVERS = "/api/v1/production/handovers/"
DASH = "/api/v1/dashboard/"

YESTERDAY = timezone.localdate() - datetime.timedelta(days=1)


def moment(day, hour, minute=0):
    return timezone.make_aware(datetime.datetime.combine(day, datetime.time(hour, minute)))


def activate(client, *codes, **hours):
    rows = [{"code": c, "is_active": True, **hours.get(c, {})} for c in codes]
    return client.put(SHIFTS, {"shifts": rows}, format="json")


def receive(orchard, tenant, user, kg="500", site=None):
    with tenant_context(tenant.id):
        return lots.receive_lot(
            tenant_id=tenant.id, user=user, article=orchard["fresh"], supplier=orchard["producer"],
            supplier_lot_code="", quantity=Decimal(kg), unit="kg", date_type="ddm",
            expiry_date=timezone.localdate() + datetime.timedelta(days=10), parcel=orchard["p_bio"], site=site,
            late_reason_code="ressaisie_papier", occurred_at=moment(YESTERDAY - datetime.timedelta(days=1), 8),
        )


def dry(client, orchard, lot, start, end, kg_in="500", kg_out="35", equipment="dryer1", **extra):
    body = {"step": "sechage", "output_article": str(orchard["dried"].id), "output_quantity": kg_out,
            "inputs": [{"lot": str(lot.id), "quantity": kg_in}], "equipment": str(orchard[equipment].id),
            "started_at": start.isoformat(), "ended_at": end.isoformat(), "late_reason_code": "ressaisie_papier",
            **extra}
    return client.post(RUNS, body, format="json")


@pytest.fixture
def shifts(client_a):
    response = activate(client_a, "matin", "apres_midi", "nuit")
    assert response.status_code == 200, response.json()
    return response.json()


# Reglage des postes ---------------------------------------------------------------------------------------------


def test_shift_catalog_is_closed_and_off_by_default(client_a):
    body = client_a.get(SHIFTS).json()
    assert [s["code"] for s in body["shifts"]] == ["journee", "jour", "matin", "apres_midi", "nuit"]
    assert not any(s["is_active"] for s in body["shifts"])
    night = next(s for s in body["shifts"] if s["code"] == "nuit")
    assert night["start"] == "22:00" and night["end"] == "06:00" and night["default_hours"] is True


def test_admin_sets_shifts_with_audit(client_a, tenant_a, shifts):
    response = activate(client_a, "jour", jour={"start": "07:00", "end": "19:00"})
    assert response.status_code == 200
    day = next(s for s in response.json()["shifts"] if s["code"] == "jour")
    assert day["is_active"] and day["start"] == "07:00" and day["end"] == "19:00" and not day["default_hours"]
    with tenant_context(tenant_a.id):
        assert AuditLog.objects.filter(entity_type="production.shiftsetting").count() == 4
        assert OutboxEvent.objects.filter(event_type="production.shifts_configured").count() == 2
    assert activate(client_a, "inconnu").status_code == 400
    assert activate(client_a, "matin", matin={"start": "06:00", "end": "06:00"}).status_code == 400


def test_only_admin_sets_shifts(tenant_a, shifts):
    production = client_for(make_user(tenant_a, "chef", role=User.Role.PRODUCTION))
    assert production.get(SHIFTS).status_code == 200
    assert activate(production, "jour").status_code == 403


# Poste d'une declaration et d'un arret --------------------------------------------------------------------------


def test_run_gets_the_shift_of_its_start(client_a, orchard, tenant_a, admin_a, shifts):
    lot = receive(orchard, tenant_a, admin_a)
    response = dry(client_a, orchard, lot, moment(YESTERDAY, 7), moment(YESTERDAY, 9), kg_in="100", kg_out="7")
    assert response.status_code == 201, response.json()
    assert response.json()["shift"] == "matin" and response.json()["shift_label"].startswith("Matin")
    # Poste de nuit : passe minuit. Nuit d'avant-hier a hier, pour que la fin ne tombe jamais dans le futur
    # (un test lance juste apres minuit finissait a 1 h 30 aujourd'hui, donc plus tard que maintenant).
    response = dry(client_a, orchard, lot, moment(YESTERDAY - datetime.timedelta(days=1), 23), moment(YESTERDAY, 1, 30),
                   kg_in="100", kg_out="7")
    assert response.status_code == 201, response.json()
    assert response.json()["shift"] == "nuit"
    # Choix explicite d'un poste actif, ou refus d'un poste inactif.
    response = dry(client_a, orchard, lot, moment(YESTERDAY, 13), moment(YESTERDAY, 15), kg_in="100", kg_out="7",
                   shift="apres_midi")
    assert response.json()["shift"] == "apres_midi"
    response = dry(client_a, orchard, lot, moment(YESTERDAY, 13), moment(YESTERDAY, 15), kg_in="100", kg_out="7",
                   shift="journee")
    assert response.status_code == 400 and "shift" in response.json()


def test_no_shift_without_active_shifts(client_a, orchard, tenant_a, admin_a):
    lot = receive(orchard, tenant_a, admin_a)
    response = dry(client_a, orchard, lot, moment(YESTERDAY, 7), moment(YESTERDAY, 9), kg_in="100", kg_out="7")
    assert response.status_code == 201 and response.json()["shift"] == ""
    response = dry(client_a, orchard, lot, moment(YESTERDAY, 7), moment(YESTERDAY, 9), kg_in="100", kg_out="7",
                   shift="matin")
    assert response.status_code == 400


def test_stop_gets_a_shift_and_options_propose_the_current_one(client_a, orchard, shifts):
    response = client_a.post(STOPS, {"equipment": str(orchard["dryer1"].id), "cause_code": "panne_mecanique",
                                     "started_at": moment(YESTERDAY, 16).isoformat(),
                                     "ended_at": moment(YESTERDAY, 17).isoformat()}, format="json")
    assert response.status_code == 201, response.json()
    assert response.json()["shift"] == "apres_midi"
    options = client_a.get(f"{RUNS}options/").json()
    assert [s["code"] for s in options["shifts"]] == ["matin", "apres_midi", "nuit"]
    assert options["current_shift"] in {"matin", "apres_midi", "nuit"}


# Passation ------------------------------------------------------------------------------------------------------


@pytest.fixture
def morning(client_a, orchard, tenant_a, admin_a, shifts):
    """Le poste du matin d'hier : un sechage, une panne terminee, une panne en cours, un lot bloque."""
    lot = receive(orchard, tenant_a, admin_a)
    assert dry(client_a, orchard, lot, moment(YESTERDAY, 7), moment(YESTERDAY, 12)).status_code == 201
    for start, end in ((moment(YESTERDAY, 8), moment(YESTERDAY, 10)), (moment(YESTERDAY, 11), None)):
        body = {"equipment": str(orchard["dryer2"].id), "cause_code": "panne_mecanique",
                "started_at": start.isoformat()}
        if end:
            body["ended_at"] = end.isoformat()
        assert client_a.post(STOPS, body, format="json").status_code == 201
    other = receive(orchard, tenant_a, admin_a, kg="50")
    assert client_a.post(f"/api/v1/lots/{other.id}/block/", {"reason_code": "contamination"},
                         format="json").status_code == 200
    return {"lot": other}


def handover(client, **extra):
    body = {"shift": "matin", "shift_date": YESTERDAY.isoformat(), "points": [{"code": "rien_a_signaler"}]}
    body.update(extra)
    return client.post(HANDOVERS, body, format="json")


def test_handover_freezes_a_summary_of_the_shift(client_a, tenant_a, orchard, morning):
    response = handover(client_a, points=[
        {"code": "equipement_a_surveiller", "equipment": str(orchard["dryer2"].id)},
        {"code": "lot_a_surveiller", "lot": str(morning["lot"].id)},
        {"code": "autre", "comment": "Clé du magasin chez le gardien"},
    ])
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["shift"] == "matin" and body["author"] == "admin_a" and body["acknowledged"] is None
    summary = body["summary"]
    assert summary["window"]["start"].startswith(YESTERDAY.isoformat())
    assert summary["runs"]["count"] == 1 and summary["runs"]["by_step"][0]["kg"] == "35.000"
    assert summary["stops"]["count"] == 2 and summary["stops"]["unplanned_hours"] >= 2
    assert [s["equipment"] for s in summary["ongoing_stops"]] == ["SEC-2"]
    assert summary["blocked_lots"]["count"] == 1 and summary["blocked_lots"]["codes"] == [morning["lot"].code]
    labels = [p["label"] for p in body["points"]]
    assert labels[0].startswith("Équipement à surveiller") and "SEC-2" in labels[0]
    assert morning["lot"].code in labels[1] and "gardien" in labels[2]
    with tenant_context(tenant_a.id):
        assert AuditLog.objects.filter(entity_type="production.shifthandover", action="create").count() == 1
        assert OutboxEvent.objects.filter(event_type="production.handover_created").count() == 1


def test_handover_points_are_checked(client_a, orchard, morning):
    assert handover(client_a, points=[]).status_code == 400
    assert handover(client_a, points=[{"code": "autre"}]).status_code == 400
    assert handover(client_a, points=[{"code": "lot_a_surveiller"}]).status_code == 400
    assert handover(client_a, points=[{"code": "rien_a_signaler"},
                                      {"code": "nettoyage_a_faire"}]).status_code == 400
    assert handover(client_a, points=[{"code": "inconnu"}]).status_code == 400
    assert handover(client_a, shift="journee").status_code == 400  # poste inactif
    tomorrow = (timezone.localdate() + datetime.timedelta(days=1)).isoformat()
    assert handover(client_a, shift_date=tomorrow).status_code == 400


def test_incoming_team_acknowledges_once(client_a, tenant_a, morning):
    created = handover(client_a).json()
    assert client_a.post(f"{HANDOVERS}{created['id']}/ack/").status_code == 400  # pas l'auteur
    incoming = client_for(make_user(tenant_a, "chef_soir", role=User.Role.PRODUCTION))
    response = incoming.post(f"{HANDOVERS}{created['id']}/ack/")
    assert response.status_code == 200, response.json()
    assert response.json()["acknowledged"]["by"] == "chef_soir"
    other = client_for(make_user(tenant_a, "op_soir", role=User.Role.OPERATEUR))
    assert other.post(f"{HANDOVERS}{created['id']}/ack/").status_code == 400
    assert client_a.get(HANDOVERS).json()[0]["acknowledged"]["by"] == "chef_soir"


def test_reader_reads_but_does_not_write(tenant_a, client_a, morning):
    created = handover(client_a).json()
    reader = client_for(make_user(tenant_a, "lecteur", role=User.Role.LECTURE))
    assert reader.get(HANDOVERS).status_code == 200
    assert reader.get(f"{HANDOVERS}{created['id']}/").status_code == 200
    assert handover(reader).status_code == 403
    assert reader.post(f"{HANDOVERS}{created['id']}/ack/").status_code == 403


def test_handover_cannot_be_changed(client_a, tenant_a, morning):
    handover(client_a)
    with tenant_context(tenant_a.id):
        with pytest.raises(DatabaseError):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("UPDATE production_shifthandover SET shift_code = 'nuit'")


def test_handover_follows_the_user_site(client_a, tenant_a, orchard, shifts):
    with tenant_context(tenant_a.id):
        north = Site.objects.create(tenant=tenant_a, name="Usine Nord")
        south = Site.objects.create(tenant=tenant_a, name="Usine Sud")
        user = make_user(tenant_a, "chef_nord", role=User.Role.PRODUCTION)
        User.objects.filter(pk=user.id).update(site=north)
        user = User.objects.select_related("site").get(pk=user.id)
    south_one = handover(client_a, site=str(south.id)).json()
    assert south_one["site"]["name"] == "Usine Sud"
    nord = client_for(user)
    mine = handover(nord)
    assert mine.status_code == 201 and mine.json()["site"]["name"] == "Usine Nord"
    assert handover(nord, site=str(south.id)).status_code == 400
    assert [h["id"] for h in nord.get(HANDOVERS).json()] == [mine.json()["id"]]
    assert nord.get(f"{HANDOVERS}{south_one['id']}/").status_code == 404
    assert nord.post(f"{HANDOVERS}{south_one['id']}/ack/").status_code == 404


def test_handover_options(client_a, morning):
    options = client_a.get(f"{HANDOVERS}options/").json()
    assert [s["code"] for s in options["shifts"]] == ["matin", "apres_midi", "nuit"]
    codes = {p["code"]: p for p in options["points"]}
    assert codes["lot_a_surveiller"]["needs"] == "lot" and codes["equipement_a_surveiller"]["needs"] == "equipment"
    assert codes["autre"]["needs"] == "comment"
    assert options["lots"] and options["equipment"]


def test_isolation_between_companies(client_a, client_b, morning):
    created = handover(client_a).json()
    assert client_b.get(HANDOVERS).json() == []
    assert client_b.get(f"{HANDOVERS}{created['id']}/").status_code == 404
    assert client_b.post(f"{HANDOVERS}{created['id']}/ack/").status_code == 404
    assert [s["is_active"] for s in client_b.get(SHIFTS).json()["shifts"]] == [False] * 5


# Tableau de bord ------------------------------------------------------------------------------------------------


def tiles(client):
    return {t["code"]: t for t in client.get(DASH, {"days": 7}).json()["tiles"]}


def test_dashboard_compares_shifts(client_a, orchard, tenant_a, admin_a, shifts):
    assert "shifts" not in tiles(client_a) or tiles(client_a)["shifts"]["empty"]
    lot = receive(orchard, tenant_a, admin_a, kg="1000")
    assert dry(client_a, orchard, lot, moment(YESTERDAY, 7), moment(YESTERDAY, 12), kg_in="500",
               kg_out="35").status_code == 201
    assert dry(client_a, orchard, lot, moment(YESTERDAY, 15), moment(YESTERDAY, 20), kg_in="500",
               kg_out="30").status_code == 201
    tile = tiles(client_a)["shifts"]
    assert tile["value"] == 3 and not tile["empty"]
    table = next(d for d in tile["detail"] if d["kind"] == "table")
    rows = {r[0]: r for r in table["rows"]}
    assert "35" in str(rows["Matin (6 h à 14 h)"][2]) and "30" in str(rows["Après-midi (14 h à 22 h)"][2])
    # Rendement par produit et par poste (les produits ne se melangent pas), et pas de comparaison sur le nombre
    # de postes actifs.
    yields = [d for d in tile["detail"] if d["kind"] == "table"][1]
    assert [r[:2] for r in yields["rows"]] == [["Mangue séchée vrac", "Matin (6 h à 14 h)"],
                                              ["Mangue séchée vrac", "Après-midi (14 h à 22 h)"]]
    assert yields["rows"][0][3] == "7 %" and tile["previous"] is None


def test_dashboard_shows_the_last_handover(client_a, tenant_a, morning):
    chief = make_user(tenant_a, "chef_jour", role=User.Role.PRODUCTION)
    chief_client = client_for(chief)
    assert "handover" in tiles(chief_client)
    created = handover(client_a).json()
    tile = tiles(chief_client)["handover"]
    assert tile["status"] == "warn" and "à lire" in tile["subtitle"]
    chief_client.post(f"{HANDOVERS}{created['id']}/ack/")
    assert tiles(chief_client)["handover"]["status"] == "ok"
    with tenant_context(tenant_a.id):
        assert Lot.objects.filter(status=Lot.Status.BLOQUE).count() == 1
