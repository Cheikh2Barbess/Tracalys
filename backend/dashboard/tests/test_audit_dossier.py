"""Dossier de preuves d'audit (certification bio), a imprimer en PDF.

Criteres d'acceptation :
- le dossier d'une periode (dates incluses, 400 jours au plus, pas dans le futur) a six sections : bilan matiere bio,
  test de traçabilite, producteurs et parcelles, separation bio, controles, non-conformites. Chaque section dit sa
  source. Il dit qu'il n'est pas un rapport d'audit et ne contient ni conclusion ni notation.
- le bilan donne, par article et statut bio, stock au debut, recu, produit, consomme, expedie, pertes, stock a la
  fin, et les rendements par etape.
- le test de traçabilite part d'un lot (choisi, sinon le dernier lot bio expedie de la periode), remonte jusqu'aux
  parcelles et descend jusqu'aux clients, avec le temps de calcul. Le nom des producteurs est remplace par un numero,
  sauf demande.
- la separation signale deux chariots de statut bio different dans un meme four en meme temps, et un changement de
  statut bio dans un four sans nettoyage enregistre entre les deux.
- ce que Tracalys ne gere pas (certificats, detecteur de metaux, analyses labo) est ecrit, jamais invente.
- chaque generation est enregistree (qui, periode, perimetre) au journal d'audit, avec un evenement.
- module activable par client (ecran Pipeline). L'operateur n'y a pas acces.
- une autre entreprise ne voit rien : dossier vide, lot ou produit d'une autre entreprise introuvable (404). Un
  compte rattache a un site ne demande pas un autre site (404).
"""

import datetime
from decimal import Decimal

from django.utils import timezone

from audit.models import AuditLog
from conftest import make_user
from core.tenancy import tenant_context
from dashboard.tests.test_reliability import receive, run
from events.models import OutboxEvent
from lots import services as lots
from lots.tests.conftest import client_for
from production import services as production
from tenants.models import Site, User

DOSSIER = "/api/v1/dashboard/audit-dossier/"
OPTIONS = "/api/v1/dashboard/audit-dossier/options/"


def post(client, **data):
    return client.post(DOSSIER, data, format="json")


def section(body, code):
    return next(s for s in body["sections"] if s["code"] == code)


def fact(sec, label):
    return next(f["value"] for f in sec["facts"] if f["label"] == label)


def rows(sec, title):
    return next(t["rows"] for t in sec["tables"] if t["title"] == title)


def dried_and_shipped(client, orchard, tenant, user):
    """500 kg de mangue bio recue, sechee en 35 kg, 10 kg expedies a l'importateur."""
    fresh = receive(orchard, tenant, user, 300)
    run(client, orchard, [(fresh, "500")], "35", 200, 100)
    with tenant_context(tenant.id):
        from lots.models import Lot

        dried = Lot.objects.get(article=orchard["dried"])
        lots.record_exit(tenant_id=tenant.id, user=user, lot_id=dried.id, movement_type="expedition",
                         quantity=Decimal("10"), partner=orchard["customer"])
    return fresh, dried


def test_six_sections_with_sources_and_not_an_audit_report(client_a, orchard, tenant_a, admin_a):
    dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    response = post(client_a)
    assert response.status_code == 200, response.json()
    body = response.json()
    assert [s["code"] for s in body["sections"]] == ["bilan", "tracabilite", "parcelles", "separation", "controles",
                                                     "non_conformites"]
    assert all(s["source"] and s["purpose"] for s in body["sections"])
    assert "pas un rapport d'audit" in body["not_a_report"]
    for key in ("conclusion", "rating", "findings"):
        assert key not in body
    assert body["from"] == timezone.localdate().replace(month=1, day=1).isoformat()
    assert any("détecteur de métaux" in m for m in body["missing"])
    assert any("Certificats" in m for m in section(body, "parcelles")["missing"])


def test_organic_material_balance_and_yields(client_a, orchard, tenant_a, admin_a):
    dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    bilan = section(post(client_a).json(), "bilan")
    table = rows(bilan, "Bilan par article et statut bio")
    fresh = next(r for r in table if r[0].startswith("MGF"))
    # Article, statut, unite, debut, recu, produit, transferts, consomme, expedie, pertes, ajustements, fin
    assert fresh[1] == "Bio" and fresh[4] == "500,0" and fresh[7] == "500,0" and fresh[-1] == "0,0"
    dried = next(r for r in table if r[0].startswith("MGS"))
    assert dried[5] == "35,0" and dried[8] == "10,0" and dried[-1] == "25,0"
    assert fact(bilan, "Matière première bio reçue") == "500,0 kg"
    yields = rows(bilan, "Rendements par étape")
    assert yields[0][0] == "Séchage" and yields[0][6] == "7,0 %"
    line = next(c for c in bilan["charts"] if c["kind"] == "line")
    assert line["series"][0]["name"] == "Matière bio reçue"
    assert any(c["kind"] == "sankey" for c in bilan["charts"])


def test_traceability_test_both_ways_hides_producer_names(client_a, orchard, tenant_a, admin_a):
    fresh, dried = dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    trace = section(post(client_a).json(), "tracabilite")
    assert trace["lot"]["code"] == dried.code  # dernier lot bio expedie
    up = rows(trace, "Amont : réceptions d'origine")
    assert up[0][0] == fresh.code and up[0][5] == "P-BIO" and up[0][7].startswith("Producteur 0")
    assert "Producteur Un" not in str(trace)
    down = rows(trace, "Aval : expéditions")
    assert down[0][4] == "Importateur" and down[0][5] == "10,0 kg"
    assert "s" in fact(trace, "Temps de calcul de Tracalys")
    named = section(post(client_a, producers=True, lot=str(fresh.id)).json(), "tracabilite")
    assert named["lot"]["code"] == fresh.code
    assert "Producteur Un" in str(named)


def test_separation_flags_mixed_dryer_and_change_without_cleaning(client_a, orchard, tenant_a, admin_a):
    bio = receive(orchard, tenant_a, admin_a, 300)
    conv = receive(orchard, tenant_a, admin_a, 290, parcel="p_conv")
    later_bio = receive(orchard, tenant_a, admin_a, 280)
    now = timezone.now()
    with tenant_context(tenant_a.id):
        dryer = orchard["dryer1"]

        def load(lot, code, minutes_ago):
            return production.load_trolley(tenant_id=tenant_a.id, user=admin_a, equipment=dryer, lot=lot,
                                           trolley_code=code, tray_count=10, temp_in_c=Decimal("60"),
                                           rh_in_pct=Decimal("30"),
                                           loaded_at=now - datetime.timedelta(minutes=minutes_ago),
                                           late_reason_code="ressaisie_papier")

        a = load(bio, "C1", 200)
        b = load(conv, "C2", 190)  # meme fruit, statut different, pendant que C1 est dedans
        for t in (a, b):
            production.unload_trolley(tenant_id=tenant_a.id, user=admin_a, trolley_id=t.id,
                                      temp_out_c=Decimal("40"), rh_out_pct=Decimal("10"),
                                      unloaded_at=now - datetime.timedelta(minutes=150))
        load(later_bio, "C3", 100)  # retour au bio sans nettoyage enregistre
    sep = section(post(client_a).json(), "separation")
    assert fact(sep, "Charges simultanées bio et non bio dans un même four") == "1"
    assert fact(sep, "Dont sans nettoyage enregistré entre les deux") == "1"
    assert fact(sep, "Déclarations mêlant des statuts bio différents") == "0"


def test_controls_and_nonconformities(client_a, orchard, tenant_a, admin_a):
    _, dried = dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    response = client_a.post(f"/api/v1/lots/{dried.id}/quality-checks/",
                             {"checks": {"humidite": "nok"}, "moisture_pct": "18.5"}, format="json")
    assert response.status_code == 201, response.json()
    body = post(client_a).json()
    controls = section(body, "controles")
    assert fact(controls, "Non conformes") == "1"
    assert rows(controls, "Contrôles de la période")[0][4] == "18,5 %"
    box = next(c for c in controls["charts"] if c["kind"] == "boxplot")
    assert box["groups"][0]["median"] == 18.5 and box["groups"][0]["n"] == 1
    nc = section(body, "non_conformites")
    assert rows(nc, "Contrôles non conformes")[0][1] == dried.code
    assert rows(nc, "Lots bloqués aujourd'hui")[0][0] == dried.code


def test_generation_is_recorded_in_the_audit_log(client_a, orchard, tenant_a, admin_a):
    dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    assert post(client_a).status_code == 200
    with tenant_context(tenant_a.id):
        from dashboard.models import DataExport

        export = DataExport.objects.get()
        assert export.kind == "dossier_audit" and export.user_id == admin_a.id and export.row_count > 0
        assert "from" in export.params and "lot" in export.params
        assert AuditLog.objects.filter(entity_type="dashboard.dataexport", action="export").count() == 1
        assert OutboxEvent.objects.filter(event_type="dashboard.data_exported").count() == 1


def test_period_is_checked(client_a):
    today = timezone.localdate()
    assert post(client_a, date_to=(today + datetime.timedelta(days=1)).isoformat()).status_code == 400
    assert post(client_a, date_from=today.isoformat(),
                date_to=(today - datetime.timedelta(days=1)).isoformat()).status_code == 400
    assert post(client_a, date_from=(today - datetime.timedelta(days=500)).isoformat()).status_code == 400
    assert post(client_a, date_from=(today - datetime.timedelta(days=30)).isoformat()).status_code == 200


def test_operator_has_no_dossier(tenant_a):
    operator = client_for(make_user(tenant_a, "op_dossier", role=User.Role.OPERATEUR))
    assert post(operator).status_code == 403
    assert operator.get(OPTIONS).status_code == 403


def test_module_can_be_switched_off_per_client(client_a, client_b, tenant_a, admin_a):
    assert client_a.get(OPTIONS).status_code == 200
    with tenant_context(tenant_a.id):
        production.configure_pipeline(tenant_id=tenant_a.id, user=admin_a,
                                      steps=[{"code": "dossier_audit", "is_active": False}])
    assert post(client_a).status_code == 400
    assert client_a.get(OPTIONS).status_code == 400
    assert post(client_b).status_code == 200  # l'autre client garde le module


def test_isolation_between_companies(client_a, client_b, orchard, tenant_a, admin_a):
    fresh, _ = dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    body = post(client_b).json()
    assert "Mangue" not in str(body["sections"])
    assert section(body, "tracabilite")["lot"] is None
    assert post(client_b, lot=str(fresh.id)).status_code == 404
    with tenant_context(tenant_a.id):
        route = production.create_route(tenant_id=tenant_a.id, user=admin_a, name="Mangue séchée",
                                        steps=["sechage"], articles=[orchard["fresh"], orchard["dried"]])
    assert post(client_a, product=str(route.id)).status_code == 200
    assert post(client_b, product=str(route.id)).status_code == 404


def test_site_user_cannot_ask_for_another_site(tenant_a, site_of_tenant_a):
    with tenant_context(tenant_a.id):
        other = Site.objects.create(tenant=tenant_a, name="Usine Sud")
    user = make_user(tenant_a, "qualite_nord", role=User.Role.QUALITE)
    with tenant_context(tenant_a.id):
        User.objects.filter(pk=user.pk).update(site=site_of_tenant_a)
        user.refresh_from_db()
    client = client_for(user)
    assert post(client, site=str(other.id)).status_code == 404
    body = post(client).json()
    assert body["site"]["name"] == "Usine A"


def test_auditor_types_the_lot_code(client_a, orchard, tenant_a, admin_a):
    fresh, _ = dried_and_shipped(client_a, orchard, tenant_a, admin_a)
    trace = section(post(client_a, lot_code=fresh.code.lower()).json(), "tracabilite")
    assert trace["lot"]["code"] == fresh.code
    assert post(client_a, lot_code="INCONNU-1").status_code == 400
